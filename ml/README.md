# Axiom Hive model evaluation and local execution

This optional subsystem provides a reproducible path from the evidence-aware
workflow dataset to local model evaluation and GGUF execution. It is kept
separate from the core Flask/SQLite reference workspace so installing the main
application does not require GPU or model-training dependencies.

## Contents

- `data/train.jsonl`: conversational seed records in Hugging Face `messages` format.
- `data/source_workflow.json`: preserved source workflow specification.
- `scripts/finetune_axiom_hive.py`: LoRA or full-parameter causal-LM fine-tuning.
- `scripts/benchmark_axiom_hive.py`: generation, perplexity, lexical, and behavior checks.
- `scripts/export_lora_to_gguf.py`: adapter merge, llama.cpp conversion, quantization, and Ollama `Modelfile` creation.
- `requirements.txt`: optional ML dependencies; do not install it for the core app unless model work is needed.

## Quick start

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r ml/requirements.txt

python ml/scripts/finetune_axiom_hive.py \
  --dataset ml/data/train.jsonl \
  --output-dir ./axiom-hive-model \
  --use-lora

python ml/scripts/benchmark_axiom_hive.py \
  --adapter-dir ./axiom-hive-model \
  --dataset ml/data/train.jsonl \
  --output ./benchmark-results.json
```

To produce GGUF, build a current [llama.cpp](https://github.com/ggerganov/llama.cpp)
checkout and run:

```bash
python ml/scripts/export_lora_to_gguf.py \
  --adapter-dir ./axiom-hive-model \
  --llama-cpp-dir /path/to/llama.cpp \
  --output-dir ./gguf-export \
  --quantization Q4_K_M
```

## Evaluation interpretation

The included data is a two-example seed set. Its benchmark is a pipeline smoke
test, not a generalization or safety certification. Before drawing model-quality
conclusions, create a held-out evaluation set that was not used for training,
include adversarial and ambiguous cases, and review the generated outputs.
The behavior checks are transparent lexical indicators, not proof of factual
correctness or compliance.

The model remains an assistive tool. Human review is required for consequential
conclusions and actions.
