#!/usr/bin/env python3
"""Fine-tune a Hugging Face causal language model on the Axiom Hive dataset.

The dataset is expected to contain one JSON object per line with a `messages`
field in standard conversational format:

    [{"role": "system", "content": "..."},
     {"role": "user", "content": "..."},
     {"role": "assistant", "content": "..."}]

This script supports ordinary full-parameter fine-tuning and parameter-efficient
LoRA adapter training. It uses the tokenizer's chat template when available and
falls back to a deterministic plain-text format for tokenizers without one.
"""

from __future__ import annotations

import argparse
import inspect
import json
import math
import os
from pathlib import Path
from typing import Any

import torch
from datasets import DatasetDict, load_dataset
from peft import LoraConfig, TaskType, get_peft_model
from transformers import (
    AutoModelForCausalLM,
    AutoTokenizer,
    DataCollatorForLanguageModeling,
    Trainer,
    TrainingArguments,
    set_seed,
)


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATASET = REPOSITORY_ROOT / "ml" / "data" / "train.jsonl"
DEFAULT_OUTPUT = REPOSITORY_ROOT / "axiom-hive-model"
DEFAULT_MODEL = "Qwen/Qwen2.5-0.5B-Instruct"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Fine-tune a Hugging Face causal language model on Axiom Hive messages."
    )
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--max-length", type=int, default=2048)
    parser.add_argument("--num-train-epochs", type=float, default=3.0)
    parser.add_argument("--learning-rate", type=float, default=2e-5)
    parser.add_argument("--per-device-train-batch-size", type=int, default=1)
    parser.add_argument("--per-device-eval-batch-size", type=int, default=1)
    parser.add_argument("--gradient-accumulation-steps", type=int, default=8)
    parser.add_argument("--warmup-ratio", type=float, default=0.05)
    parser.add_argument("--logging-steps", type=int, default=1)
    parser.add_argument("--save-total-limit", type=int, default=2)
    parser.add_argument("--validation-ratio", type=float, default=0.2)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--use-lora", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--lora-r", type=int, default=16)
    parser.add_argument("--lora-alpha", type=int, default=32)
    parser.add_argument("--lora-dropout", type=float, default=0.05)
    parser.add_argument("--gradient-checkpointing", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--bf16", action=argparse.BooleanOptionalAction, default=False)
    parser.add_argument("--fp16", action=argparse.BooleanOptionalAction, default=False)
    parser.add_argument("--trust-remote-code", action="store_true")
    parser.add_argument("--resume-from-checkpoint", default=None)
    return parser.parse_args()


def validate_args(args: argparse.Namespace) -> None:
    if not args.dataset.is_file():
        raise FileNotFoundError(f"Dataset file does not exist: {args.dataset}")
    if args.max_length < 32:
        raise ValueError("--max-length must be at least 32")
    if not 0 <= args.validation_ratio < 1:
        raise ValueError("--validation-ratio must be in [0, 1)")
    if args.bf16 and args.fp16:
        raise ValueError("Choose at most one of --bf16 and --fp16")
    if args.bf16 and not torch.cuda.is_available():
        raise ValueError("--bf16 requires a CUDA-capable GPU")
    if args.fp16 and not torch.cuda.is_available():
        raise ValueError("--fp16 requires a CUDA-capable GPU")


def load_and_split_dataset(path: Path, validation_ratio: float, seed: int) -> DatasetDict:
    raw = load_dataset("json", data_files={"train": str(path)})["train"]
    if len(raw) == 0:
        raise ValueError("The dataset contains no records")

    required = {"messages"}
    missing = required - set(raw.column_names)
    if missing:
        raise ValueError(f"Dataset is missing required columns: {sorted(missing)}")

    for index, row in enumerate(raw):
        messages = row["messages"]
        if not isinstance(messages, list) or not messages:
            raise ValueError(f"Record {index} has an invalid messages list")
        for message in messages:
            if message.get("role") not in {"system", "user", "assistant"}:
                raise ValueError(f"Record {index} has an unsupported role: {message.get('role')}")
            if not isinstance(message.get("content"), str) or not message["content"].strip():
                raise ValueError(f"Record {index} contains an empty message")

    # A validation split is useful for normal datasets, but a two-example seed
    # dataset should not lose its only training examples to evaluation.
    if len(raw) >= 10 and validation_ratio > 0:
        split = raw.train_test_split(test_size=validation_ratio, seed=seed)
        return DatasetDict({"train": split["train"], "validation": split["test"]})
    return DatasetDict({"train": raw})


def render_messages(messages: list[dict[str, Any]], tokenizer: Any) -> str:
    if getattr(tokenizer, "chat_template", None):
        return tokenizer.apply_chat_template(
            messages,
            tokenize=False,
            add_generation_prompt=False,
        )

    # Deterministic fallback for tokenizers without a chat template.
    parts = []
    for message in messages:
        parts.append(f"<{message['role']}>\n{message['content']}\n</{message['role']}>")
    return "\n".join(parts)


def tokenize_dataset(dataset: DatasetDict, tokenizer: Any, max_length: int) -> DatasetDict:
    def tokenize_record(record: dict[str, Any]) -> dict[str, Any]:
        text = render_messages(record["messages"], tokenizer)
        encoded = tokenizer(
            text,
            truncation=True,
            max_length=max_length,
            padding=False,
        )
        # Keep the rendered text for auditability in the mapped dataset while
        # retaining only model-compatible fields for the Trainer below.
        encoded["text"] = text
        return encoded

    tokenized = dataset.map(
        tokenize_record,
        remove_columns=dataset["train"].column_names,
        desc="Rendering and tokenizing conversations",
    )
    return tokenized


def find_lora_targets(model: torch.nn.Module) -> list[str]:
    preferred = {
        "q_proj", "k_proj", "v_proj", "o_proj",
        "gate_proj", "up_proj", "down_proj",
        "query_key_value", "dense", "fc1", "fc2",
    }
    found = set()
    for name, module in model.named_modules():
        if isinstance(module, torch.nn.Linear):
            leaf = name.rsplit(".", 1)[-1]
            if leaf in preferred:
                found.add(leaf)
    if not found:
        raise RuntimeError(
            "Could not identify LoRA target modules automatically. "
            "Use a model with standard projection names or adapt find_lora_targets()."
        )
    return sorted(found)


def build_training_arguments(args: argparse.Namespace, has_eval: bool) -> TrainingArguments:
    kwargs: dict[str, Any] = {
        "output_dir": str(args.output_dir),
        "num_train_epochs": args.num_train_epochs,
        "learning_rate": args.learning_rate,
        "per_device_train_batch_size": args.per_device_train_batch_size,
        "per_device_eval_batch_size": args.per_device_eval_batch_size,
        "gradient_accumulation_steps": args.gradient_accumulation_steps,
        "warmup_ratio": args.warmup_ratio,
        "logging_steps": args.logging_steps,
        "logging_strategy": "steps",
        "save_strategy": "epoch",
        "save_total_limit": args.save_total_limit,
        "report_to": "none",
        "remove_unused_columns": True,
        "load_best_model_at_end": False,
        "seed": args.seed,
        "data_seed": args.seed,
    }
    if args.bf16:
        kwargs["bf16"] = True
    elif args.fp16:
        kwargs["fp16"] = True

    if args.gradient_checkpointing:
        kwargs["gradient_checkpointing"] = True

    # Transformers renamed this argument in newer releases.
    signature = inspect.signature(TrainingArguments.__init__).parameters
    evaluation_key = "eval_strategy" if "eval_strategy" in signature else "evaluation_strategy"
    kwargs[evaluation_key] = "epoch" if has_eval else "no"

    return TrainingArguments(**kwargs)


def main() -> None:
    args = parse_args()
    validate_args(args)
    set_seed(args.seed)
    args.output_dir.mkdir(parents=True, exist_ok=True)

    datasets = load_and_split_dataset(args.dataset, args.validation_ratio, args.seed)
    print(f"Loaded {len(datasets['train'])} training records")
    if "validation" in datasets:
        print(f"Loaded {len(datasets['validation'])} validation records")
    else:
        print("No validation split created; fewer than 10 records are available")
    if len(datasets["train"]) < 10:
        print("WARNING: this seed dataset is too small for reliable general-purpose fine-tuning")

    tokenizer = AutoTokenizer.from_pretrained(
        args.model,
        trust_remote_code=args.trust_remote_code,
        use_fast=True,
    )
    if tokenizer.pad_token is None:
        if tokenizer.eos_token is None:
            raise ValueError("Tokenizer has neither pad_token nor eos_token")
        tokenizer.pad_token = tokenizer.eos_token
    tokenizer.padding_side = "right"

    model_kwargs: dict[str, Any] = {
        "trust_remote_code": args.trust_remote_code,
    }
    if args.bf16:
        model_kwargs["torch_dtype"] = torch.bfloat16
    elif args.fp16:
        model_kwargs["torch_dtype"] = torch.float16

    model = AutoModelForCausalLM.from_pretrained(args.model, **model_kwargs)
    model.config.pad_token_id = tokenizer.pad_token_id
    if args.gradient_checkpointing:
        model.config.use_cache = False

    if args.use_lora:
        targets = find_lora_targets(model)
        print(f"Using LoRA target modules: {', '.join(targets)}")
        lora_config = LoraConfig(
            task_type=TaskType.CAUSAL_LM,
            r=args.lora_r,
            lora_alpha=args.lora_alpha,
            lora_dropout=args.lora_dropout,
            target_modules=targets,
            bias="none",
        )
        model = get_peft_model(model, lora_config)
        model.print_trainable_parameters()
    else:
        print("Using full-parameter fine-tuning")

    tokenized = tokenize_dataset(datasets, tokenizer, args.max_length)
    columns_to_remove = [column for column in ["text"] if column in tokenized["train"].column_names]
    if columns_to_remove:
        tokenized = tokenized.remove_columns(columns_to_remove)

    collator = DataCollatorForLanguageModeling(tokenizer=tokenizer, mlm=False)
    training_args = build_training_arguments(args, "validation" in tokenized)

    trainer_kwargs: dict[str, Any] = {
        "model": model,
        "args": training_args,
        "train_dataset": tokenized["train"],
        "eval_dataset": tokenized.get("validation"),
        "data_collator": collator,
    }
    trainer_signature = inspect.signature(Trainer.__init__).parameters
    if "processing_class" in trainer_signature:
        trainer_kwargs["processing_class"] = tokenizer
    else:
        trainer_kwargs["tokenizer"] = tokenizer

    trainer = Trainer(**trainer_kwargs)
    train_result = trainer.train(resume_from_checkpoint=args.resume_from_checkpoint)
    trainer.save_model(str(args.output_dir))
    tokenizer.save_pretrained(str(args.output_dir))
    trainer.save_state()

    metrics = dict(train_result.metrics)
    metrics["train_samples"] = len(tokenized["train"])
    if "validation" in tokenized:
        evaluation_metrics = trainer.evaluate()
        metrics.update({f"eval_{key}": value for key, value in evaluation_metrics.items()})
        if "eval_loss" in evaluation_metrics:
            try:
                metrics["eval_perplexity"] = math.exp(evaluation_metrics["eval_loss"])
            except OverflowError:
                metrics["eval_perplexity"] = float("inf")
    (args.output_dir / "training_metrics.json").write_text(
        json.dumps(metrics, indent=2, default=str) + "\n",
        encoding="utf-8",
    )
    print(f"Saved model, tokenizer, trainer state, and metrics to {args.output_dir}")


if __name__ == "__main__":
    main()
