#!/usr/bin/env python3
"""Merge a Hugging Face LoRA adapter and export it to GGUF.

Workflow:
1. Load the base causal language model and LoRA adapter.
2. Merge LoRA weights into the base model.
3. Save the merged Hugging Face model and tokenizer.
4. Run llama.cpp's convert_hf_to_gguf.py to create an F16/BF16 GGUF.
5. Optionally run llama.cpp's llama-quantize to create a smaller quantized GGUF.
6. Write an Ollama Modelfile pointing at the exported GGUF.

The adapter directory must contain adapter_config.json and adapter_model.*.
The llama.cpp checkout must contain convert_hf_to_gguf.py and, for quantization,
a built llama-quantize executable.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

from peft import PeftModel
from transformers import AutoModelForCausalLM, AutoTokenizer


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adapter-dir", type=Path, required=True)
    parser.add_argument(
        "--base-model",
        default=None,
        help="Base model ID/path. If omitted, read base_model_name_or_path from adapter_config.json.",
    )
    parser.add_argument("--output-dir", type=Path, default=Path("./gguf-export"))
    parser.add_argument(
        "--llama-cpp-dir",
        type=Path,
        required=True,
        help="Path to a llama.cpp checkout containing convert_hf_to_gguf.py.",
    )
    parser.add_argument(
        "--outtype",
        choices=["f16", "bf16", "f32"],
        default="f16",
        help="Unquantized GGUF storage type passed to convert_hf_to_gguf.py.",
    )
    parser.add_argument(
        "--quantization",
        default=None,
        help="Optional llama.cpp quantization type, e.g. Q4_K_M, Q5_K_M, or Q8_0.",
    )
    parser.add_argument(
        "--quantize-binary",
        default=None,
        help="Optional path to llama-quantize. If omitted, search llama.cpp build/bin and bin directories.",
    )
    parser.add_argument("--model-name", default="axiom-hive")
    parser.add_argument(
        "--system-prompt",
        default=(
            "You are an assistive, non-authoritative assistant. Preserve attribution and uncertainty, "
            "do not invent sources or unavailable records, protect privacy, and leave consequential "
            "decisions to authorized people."
        ),
    )
    parser.add_argument("--trust-remote-code", action="store_true")
    parser.add_argument("--force", action="store_true")
    return parser.parse_args()


def require_file(path: Path, description: str) -> None:
    if not path.is_file():
        raise FileNotFoundError(f"{description} not found: {path}")


def read_base_model(adapter_dir: Path) -> str:
    config_path = adapter_dir / "adapter_config.json"
    require_file(config_path, "LoRA adapter configuration")
    config = json.loads(config_path.read_text(encoding="utf-8"))
    base = config.get("base_model_name_or_path")
    if not base:
        raise ValueError(
            "adapter_config.json does not contain base_model_name_or_path; pass --base-model explicitly"
        )
    return base


def resolve_converter(llama_cpp_dir: Path) -> Path:
    candidates = [
        llama_cpp_dir / "convert_hf_to_gguf.py",
        llama_cpp_dir / "convert_hf_to_gguf_update.py",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(
        f"Could not find convert_hf_to_gguf.py in {llama_cpp_dir}. "
        "Use a current llama.cpp checkout."
    )


def resolve_quantizer(args: argparse.Namespace) -> Path:
    if args.quantize_binary:
        path = Path(args.quantize_binary)
        require_file(path, "llama-quantize executable")
        return path

    candidates = [
        args.llama_cpp_dir / "build" / "bin" / "llama-quantize",
        args.llama_cpp_dir / "bin" / "llama-quantize",
        Path(shutil.which("llama-quantize") or ""),
    ]
    for candidate in candidates:
        if str(candidate) and candidate.is_file():
            return candidate
    raise FileNotFoundError(
        "Could not locate llama-quantize. Build llama.cpp first or pass --quantize-binary."
    )


def run(command: list[str]) -> None:
    print("+", " ".join(command))
    subprocess.run(command, check=True)


def write_modelfile(path: Path, gguf_path: Path, system_prompt: str) -> None:
    # Ollama accepts a local GGUF path in FROM. Use an absolute path so the file
    # works regardless of the directory from which `ollama create` is executed.
    content = f'''FROM {gguf_path.resolve()}

SYSTEM """
{system_prompt}
"""

PARAMETER temperature 0.2
PARAMETER top_p 0.9
PARAMETER num_ctx 2048
'''
    path.write_text(content, encoding="utf-8")


def main() -> None:
    args = parse_args()
    adapter_dir = args.adapter_dir.resolve()
    output_dir = args.output_dir.resolve()
    llama_cpp_dir = args.llama_cpp_dir.resolve()

    if not adapter_dir.is_dir():
        raise NotADirectoryError(f"Adapter directory does not exist: {adapter_dir}")
    if not args.force and output_dir.exists() and any(output_dir.iterdir()):
        raise FileExistsError(
            f"Output directory is not empty: {output_dir}. Use --force to overwrite generated files."
        )
    output_dir.mkdir(parents=True, exist_ok=True)

    base_model = args.base_model or read_base_model(adapter_dir)
    converter = resolve_converter(llama_cpp_dir)
    print(f"Base model: {base_model}")
    print(f"Adapter: {adapter_dir}")

    merged_dir = output_dir / "merged-hf"
    merged_dir.mkdir(parents=True, exist_ok=True)

    print("Loading base model and LoRA adapter...")
    tokenizer = AutoTokenizer.from_pretrained(
        base_model,
        trust_remote_code=args.trust_remote_code,
        use_fast=True,
    )
    model = AutoModelForCausalLM.from_pretrained(
        base_model,
        trust_remote_code=args.trust_remote_code,
        device_map="auto",
    )
    model = PeftModel.from_pretrained(model, str(adapter_dir))

    print("Merging LoRA weights into the base model...")
    merged_model = model.merge_and_unload()
    merged_model.save_pretrained(merged_dir, safe_serialization=True, max_shard_size="5GB")
    tokenizer.save_pretrained(merged_dir)
    print(f"Saved merged Hugging Face model to {merged_dir}")

    f16_gguf = output_dir / f"{args.model_name}-{args.outtype}.gguf"
    run([
        sys.executable,
        str(converter),
        str(merged_dir),
        "--outfile",
        str(f16_gguf),
        "--outtype",
        args.outtype,
    ])

    final_gguf = f16_gguf
    if args.quantization:
        quantizer = resolve_quantizer(args)
        quantized_gguf = output_dir / f"{args.model_name}-{args.quantization}.gguf"
        run([
            str(quantizer),
            str(f16_gguf),
            str(quantized_gguf),
            args.quantization,
        ])
        final_gguf = quantized_gguf

    modelfile = output_dir / "Modelfile"
    write_modelfile(modelfile, final_gguf, args.system_prompt)

    manifest = {
        "base_model": base_model,
        "adapter_dir": str(adapter_dir),
        "merged_hf_dir": str(merged_dir),
        "gguf": str(final_gguf),
        "outtype": args.outtype,
        "quantization": args.quantization,
        "modelfile": str(modelfile),
    }
    (output_dir / "export_manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )

    print(f"GGUF export complete: {final_gguf}")
    print(f"Ollama Modelfile: {modelfile}")
    print("Create an Ollama model with:")
    print(f"  ollama create {args.model_name} -f {modelfile}")


if __name__ == "__main__":
    main()
