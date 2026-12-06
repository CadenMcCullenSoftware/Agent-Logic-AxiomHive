# Agent-Logic-AxiomHive

A documentation-forward reference project for evidence-grounded, user-controlled AI research operations.

Agent-Logic-AxiomHive combines design documents, a structured agent record schema, a local Flask/SQLite workspace, workflow tooling, governance materials, and an optional local model-evaluation pipeline.

## What is included

- **Structured agent records** — [design.md](./design.md) and [agent-design.schema.json](./agent-design.schema.json)
- **Primary design** — [Agent Design: Evidence-Grounded, User-Controlled Research Assistant.md](./Agent%20Design:%20Evidence-Grounded,%20User-Controlled%20Research%20Assistant.md)
- **Reference workspace** — projects, evidence records, claims, corrections, workflows, task runs, agent coordination, and audit events
- **Governance documents** — purpose, information hierarchy, pre-output audit, threat modeling, verification policy, and privacy/compliance guidance
- **Optional ML workflow** — LoRA or full-parameter fine-tuning, benchmarking, GGUF export, and Ollama model-file generation

## Quick start

Python 3 is required.

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
python3 app.py
```

Open:

- [http://127.0.0.1:5000/workspace](http://127.0.0.1:5000/workspace) — project workspace
- [http://127.0.0.1:5000/](http://127.0.0.1:5000/) — catalog browser

The workspace stores application records in `workspace.db`, separate from `catalog.db`.

## Repository map

### Core design

- [Agent Design: Evidence-Grounded, User-Controlled Research Assistant.md](./Agent%20Design:%20Evidence-Grounded,%20User-Controlled%20Research%20Assistant.md) — primary operating model
- [design.md](./design.md) — agent-record specification
- [agent-design.schema.json](./agent-design.schema.json) — JSON Schema
- [example-agent-record.json](./example-agent-record.json) — valid example record
- [complete-appendix.pdf](./complete-appendix.pdf) — supplemental appendix

### Supporting principles

- [1. Preserving user control.md](./1.%20Preserving%20user%20control.md)
- [Preserving user control.md](./Preserving%20user%20control.md)
- [Evidence-supported conclusions.md](./Evidence-supported%20conclusions.md)
- [Principle 2: Explicit approval before automated action.md](./Principle%202:%20Explicit%20approval%20before%20automated%20action.md)
- [Principle 3: Verifying that sources and scripts exist.md](./Principle%203:%20Verifying%20that%20sources%20and%20scripts%20exist.md)
- [Principle 4: Supportive partner stance without reframing opinion as fact.md](./Principle%204:%20Supportive%20partner%20stance%20without%20reframing%20opinion%20as%20fact.md)
- [Compliance versus correctness.md](./Compliance%20versus%20correctness.md)
- [Safe knowledge sharing within operational boundaries.md](./Safe%20knowledge%20sharing%20within%20operational%20boundaries.md)
- [Avoiding unrequested interpretation.md](./Avoiding%20unrequested%20interpretation.md)
- [Attribution and credit in AI-assisted work.md](./Attribution%20and%20credit%20in%20AI-assisted%20work.md)
- [Collective learning without damage.md](./Collective%20learning%20without%20damage.md)
- [SKILL.md](./SKILL.md) — deterministic orchestration contract, separate from the Flask workspace

### Governance and operations

- [docs/SYSTEM_PURPOSE.md](./docs/SYSTEM_PURPOSE.md)
- [docs/INFORMATION_HIERARCHY.md](./docs/INFORMATION_HIERARCHY.md)
- [docs/PRE_OUTPUT_AUDIT.md](./docs/PRE_OUTPUT_AUDIT.md)
- [docs/pre_output_audit_checklist.template.json](./docs/pre_output_audit_checklist.template.json)
- [docs/THREAT_MODEL_RED_TEAM_AUDIT_LOGGING.md](./docs/THREAT_MODEL_RED_TEAM_AUDIT_LOGGING.md)
- [docs/UNSOURCED_STATEMENT_VERIFICATION_POLICY.md](./docs/UNSOURCED_STATEMENT_VERIFICATION_POLICY.md)
- [docs/VALUE_PROPOSITION_COMPLIANCE_PRIVACY.md](./docs/VALUE_PROPOSITION_COMPLIANCE_PRIVACY.md)
- [docs/EVIDENCE_SOURCING_STANDARDS.md](./docs/EVIDENCE_SOURCING_STANDARDS.md)

## Workspace capabilities

The local workspace includes:

- Projects with objectives, notes, and source records
- Claims labeled as evidence, inference, hypothesis, or opinion
- Source links, support status, uncertainty, verification criteria, and opinion attribution
- Contract-validated pre-output audit records
- User-triggered HTTPS retrieval limited to public IP addresses, with redirects disabled and a 2 MiB text limit
- Correction records categorized as A–F
- JSON workflow validation for shape, dependencies, task configuration, ordering, and agent assignments
- Task runs with queued, running, completed, failed, skipped, and human-review states
- Registered operations for source review, note creation, correction organization, and human-review pauses
- Agent roles, coordination messages, task assignment references, and audit events
- CLI commands for project listing, workflow validation, and explicitly confirmed local workflow execution

The pre-output review is a deterministic metadata check with recorded human attestations. It does not assess claim meaning or truth, certify source quality, or replace human sign-off.

Workflow execution invokes only registered local task types. Workflow JSON cannot run shell commands.

## Command-line examples

```bash
python3 platform_cli.py projects
python3 platform_cli.py validate-workflow workflow.json
python3 platform_cli.py run-workflow PROJECT_ID workflow.json --confirm
python3 pre_output_audit.py validate docs/pre_output_audit_checklist.template.json
```

## Validation

Run from the repository root:

```bash
python3 -m pytest -q
python3 pre_output_audit.py validate docs/pre_output_audit_checklist.template.json
python3 catalog_engine.py --tool validate
python3 catalog_engine.py --tool selftest --database :memory:
python3 -m py_compile catalog_engine.py workspace.py platform_cli.py app.py pre_output_audit.py test_catalog_engine.py test_app.py test_workspace.py test_pre_output_audit.py
```

The repository currently includes:

- 14 catalog-engine tests
- 19 Flask catalog-route tests
- 10 workspace tests
- 7 pre-output audit tests
- Catalog schema validation and engine self-tests
- Python compilation checks

## Optional model evaluation

The `ml/` directory contains an isolated Hugging Face workflow. It is optional and is not required to run or test the core application.

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r ml/requirements.txt

python3 ml/scripts/finetune_axiom_hive.py \
  --dataset ml/data/train.jsonl \
  --use-lora

python3 ml/scripts/benchmark_axiom_hive.py \
  --adapter-dir ./axiom-hive-model \
  --dataset ml/data/train.jsonl \
  --output ./benchmark-results.json
```

See [ml/README.md](./ml/README.md) for GGUF export and execution details.

The supplied training data contains only two records and is a smoke-test fixture, not a held-out generalization or safety evaluation. Behavior checks are lexical indicators, not proof of factual correctness or compliance.

## Limitations

This is a local reference implementation, not a production deployment package.

- No hosted multi-user isolation is included
- Authentication and access control require deployment-specific implementation
- Automated feature and security tests remain limited
- Pre-output audit and red-team materials are reference mechanisms, not full runtime enforcement
- Independent adversarial testing has not established safety or compliance
- Correction category names are not specified beyond categories A–F
- Model fine-tuning requires a held-out evaluation set and human review

Do not treat syntax-valid, compliance-shaped, or structurally accepted output as proof that a claim is true.

## Contributing

Contributions should preserve the project’s core distinctions:

- evidence, inference, hypothesis, and opinion
- structural validity and factual support
- compliance and correctness
- user authority and consequential-action approval
- source verification and explicit uncertainty

## License

This project is licensed under the [MIT License](./LICENSE).
