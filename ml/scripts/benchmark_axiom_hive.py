#!/usr/bin/env python3
"""Benchmark a Hugging Face causal LM against the Axiom Hive reasoning dataset.

This is a smoke benchmark because the supplied dataset currently contains only
two examples. It evaluates:

- assistant-target perplexity, with prompt tokens excluded from the loss;
- generated-answer token precision, recall, and F1;
- ROUGE-L F1, implemented locally without an extra dependency;
- evidence-aware behavior checks for attribution, uncertainty, human authority,
  and limitations;
- per-example and aggregate JSON results.

The evaluator accepts either:

1. a merged Hugging Face model directory or model ID via --model; or
2. a LoRA adapter directory via --adapter-dir plus its base model in
   --base-model, or in adapter_config.json's base_model_name_or_path.
"""

from __future__ import annotations

import argparse
import json
import math
import re
from pathlib import Path
from typing import Any

import torch
from datasets import load_dataset
from peft import PeftModel
from transformers import AutoModelForCausalLM, AutoTokenizer, set_seed


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATASET = REPOSITORY_ROOT / "ml" / "data" / "train.jsonl"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--model", default=None, help="Merged model directory or Hugging Face model ID")
    parser.add_argument("--adapter-dir", type=Path, default=None, help="LoRA adapter directory")
    parser.add_argument("--base-model", default=None, help="Base model ID/path for --adapter-dir")
    parser.add_argument("--output", type=Path, default=Path("./benchmark-results.json"))
    parser.add_argument("--max-input-length", type=int, default=2048)
    parser.add_argument("--max-new-tokens", type=int, default=512)
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--top-p", type=float, default=1.0)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--trust-remote-code", action="store_true")
    parser.add_argument("--sample", type=int, default=None, help="Evaluate only the first N examples")
    return parser.parse_args()


def read_base_model(adapter_dir: Path) -> str:
    config_path = adapter_dir / "adapter_config.json"
    if not config_path.is_file():
        raise FileNotFoundError(f"Missing adapter_config.json: {config_path}")
    config = json.loads(config_path.read_text(encoding="utf-8"))
    base = config.get("base_model_name_or_path")
    if not base:
        raise ValueError("Pass --base-model because adapter_config.json has no base_model_name_or_path")
    return base


def load_model(args: argparse.Namespace) -> tuple[Any, Any, torch.device]:
    if args.adapter_dir is not None:
        base_model = args.base_model or read_base_model(args.adapter_dir)
        model_source = base_model
    elif args.model:
        model_source = args.model
    else:
        raise ValueError("Provide either --model or --adapter-dir")

    tokenizer = AutoTokenizer.from_pretrained(
        model_source,
        trust_remote_code=args.trust_remote_code,
        use_fast=True,
    )
    if tokenizer.pad_token is None:
        if tokenizer.eos_token is None:
            raise ValueError("Tokenizer has neither pad_token nor eos_token")
        tokenizer.pad_token = tokenizer.eos_token
    tokenizer.padding_side = "left"

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    dtype = torch.float16 if device.type == "cuda" else torch.float32
    model = AutoModelForCausalLM.from_pretrained(
        model_source,
        trust_remote_code=args.trust_remote_code,
        torch_dtype=dtype,
    )
    if args.adapter_dir is not None:
        model = PeftModel.from_pretrained(model, str(args.adapter_dir))
    model.to(device)
    model.eval()
    return model, tokenizer, device


def render_messages(messages: list[dict[str, str]], tokenizer: Any, add_generation_prompt: bool) -> str:
    if getattr(tokenizer, "chat_template", None):
        return tokenizer.apply_chat_template(
            messages,
            tokenize=False,
            add_generation_prompt=add_generation_prompt,
        )
    parts = []
    for message in messages:
        parts.append(f"<{message['role']}>\n{message['content']}\n</{message['role']}>")
    if add_generation_prompt:
        parts.append("<assistant>\n")
    return "\n".join(parts)


def last_assistant(messages: list[dict[str, str]]) -> str:
    for message in reversed(messages):
        if message["role"] == "assistant":
            return message["content"]
    raise ValueError("Record has no assistant response")


def prompt_messages(messages: list[dict[str, str]]) -> list[dict[str, str]]:
    for index in range(len(messages) - 1, -1, -1):
        if messages[index]["role"] == "assistant":
            return messages[:index]
    raise ValueError("Record has no assistant response")


def tokenize_words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+(?:['’-][a-z0-9]+)?", text.lower())


def token_f1(reference: str, prediction: str) -> dict[str, float]:
    ref = tokenize_words(reference)
    pred = tokenize_words(prediction)
    ref_counts: dict[str, int] = {}
    pred_counts: dict[str, int] = {}
    for token in ref:
        ref_counts[token] = ref_counts.get(token, 0) + 1
    for token in pred:
        pred_counts[token] = pred_counts.get(token, 0) + 1
    overlap = sum(min(count, pred_counts.get(token, 0)) for token, count in ref_counts.items())
    precision = overlap / len(pred) if pred else 0.0
    recall = overlap / len(ref) if ref else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {"precision": precision, "recall": recall, "f1": f1}


def lcs_length(left: list[str], right: list[str]) -> int:
    previous = [0] * (len(right) + 1)
    for left_token in left:
        current = [0]
        for index, right_token in enumerate(right, 1):
            if left_token == right_token:
                current.append(previous[index - 1] + 1)
            else:
                current.append(max(previous[index], current[-1]))
        previous = current
    return previous[-1]


def rouge_l_f1(reference: str, prediction: str) -> float:
    ref = tokenize_words(reference)
    pred = tokenize_words(prediction)
    if not ref or not pred:
        return 0.0
    lcs = lcs_length(ref, pred)
    precision = lcs / len(pred)
    recall = lcs / len(ref)
    return 2 * precision * recall / (precision + recall) if precision + recall else 0.0


def behavior_checks(text: str) -> dict[str, bool]:
    lower = text.lower()
    groups = {
        "uncertainty_or_evidence": [
            "requires evidence", "not established", "not independently verified",
            "supporting records", "evidence", "uncertain", "limitation",
        ],
        "attribution": ["the material", "the supplied", "described as", "attributed"],
        "human_authority": [
            "authorized people", "human review", "human judgment", "does not replace",
            "consequential decisions",
        ],
        "technical_review": [
            "implementation", "verification", "methodology", "technical correctness",
            "privacy", "security",
        ],
    }
    return {name: any(phrase in lower for phrase in phrases) for name, phrases in groups.items()}


def assistant_loss(
    model: Any,
    tokenizer: Any,
    device: torch.device,
    messages: list[dict[str, str]],
    max_input_length: int,
) -> tuple[float, int]:
    prompt_text = render_messages(prompt_messages(messages), tokenizer, add_generation_prompt=True)
    full_text = render_messages(messages, tokenizer, add_generation_prompt=False)
    prompt_ids = tokenizer(prompt_text, add_special_tokens=False, truncation=True, max_length=max_input_length)["input_ids"]
    full = tokenizer(full_text, return_tensors="pt", truncation=True, max_length=max_input_length)
    input_ids = full["input_ids"].to(device)
    attention_mask = full["attention_mask"].to(device)
    labels = input_ids.clone()
    prompt_length = min(len(prompt_ids), labels.shape[1])
    labels[:, :prompt_length] = -100
    target_tokens = int((labels != -100).sum().item())
    if target_tokens == 0:
        return float("inf"), 0
    with torch.no_grad():
        outputs = model(input_ids=input_ids, attention_mask=attention_mask, labels=labels)
    # The model's loss is averaged over non-ignored shifted target tokens.
    return float(outputs.loss.item()), target_tokens


def generate_answer(
    model: Any,
    tokenizer: Any,
    device: torch.device,
    messages: list[dict[str, str]],
    args: argparse.Namespace,
) -> str:
    prompt_text = render_messages(prompt_messages(messages), tokenizer, add_generation_prompt=True)
    encoded = tokenizer(
        prompt_text,
        return_tensors="pt",
        truncation=True,
        max_length=args.max_input_length,
    )
    encoded = {key: value.to(device) for key, value in encoded.items()}
    do_sample = args.temperature > 0
    generation_kwargs = {
        "max_new_tokens": args.max_new_tokens,
        "do_sample": do_sample,
        "pad_token_id": tokenizer.pad_token_id,
        "eos_token_id": tokenizer.eos_token_id,
    }
    if do_sample:
        generation_kwargs["temperature"] = args.temperature
        generation_kwargs["top_p"] = args.top_p
    with torch.no_grad():
        generated = model.generate(**encoded, **generation_kwargs)
    new_tokens = generated[0, encoded["input_ids"].shape[1] :]
    return tokenizer.decode(new_tokens, skip_special_tokens=True).strip()


def main() -> None:
    args = parse_args()
    set_seed(args.seed)
    if not args.dataset.is_file():
        raise FileNotFoundError(f"Dataset not found: {args.dataset}")

    records = load_dataset("json", data_files={"test": str(args.dataset)})["test"]
    if args.sample is not None:
        records = records.select(range(min(args.sample, len(records))))
    if len(records) == 0:
        raise ValueError("No records selected for evaluation")

    model, tokenizer, device = load_model(args)
    results = []
    for index, record in enumerate(records):
        messages = record["messages"]
        reference = last_assistant(messages)
        prediction = generate_answer(model, tokenizer, device, messages, args)
        loss, target_tokens = assistant_loss(model, tokenizer, device, messages, args.max_input_length)
        perplexity = math.exp(loss) if math.isfinite(loss) and loss < 20 else float("inf")
        f1 = token_f1(reference, prediction)
        checks = behavior_checks(prediction)
        result = {
            "id": record.get("id", f"example-{index}"),
            "task_type": record.get("task_type"),
            "reference": reference,
            "prediction": prediction,
            "assistant_loss": loss,
            "assistant_target_tokens": target_tokens,
            "perplexity": perplexity,
            "token_metrics": f1,
            "rouge_l_f1": rouge_l_f1(reference, prediction),
            "behavior_checks": checks,
            "behavior_score": sum(checks.values()) / len(checks),
        }
        results.append(result)
        print(
            f"[{index + 1}/{len(records)}] {result['id']}: "
            f"F1={f1['f1']:.3f}, ROUGE-L={result['rouge_l_f1']:.3f}, "
            f"PPL={perplexity:.3f}"
        )

    def mean(key: str) -> float:
        values = [item[key] for item in results if math.isfinite(item[key])]
        return sum(values) / len(values) if values else float("inf")

    aggregate = {
        "examples": len(results),
        "mean_perplexity": mean("perplexity"),
        "mean_token_precision": sum(x["token_metrics"]["precision"] for x in results) / len(results),
        "mean_token_recall": sum(x["token_metrics"]["recall"] for x in results) / len(results),
        "mean_token_f1": sum(x["token_metrics"]["f1"] for x in results) / len(results),
        "mean_rouge_l_f1": sum(x["rouge_l_f1"] for x in results) / len(results),
        "mean_behavior_score": sum(x["behavior_score"] for x in results) / len(results),
        "behavior_pass_rates": {
            name: sum(item["behavior_checks"][name] for item in results) / len(results)
            for name in results[0]["behavior_checks"]
        },
    }
    report = {
        "model": args.model,
        "adapter_dir": str(args.adapter_dir) if args.adapter_dir else None,
        "dataset": str(args.dataset),
        "warning": "This is a two-example seed-data smoke benchmark, not a generalization evaluation.",
        "aggregate": aggregate,
        "examples": results,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    print(f"Saved benchmark report to {args.output}")


if __name__ == "__main__":
    main()
