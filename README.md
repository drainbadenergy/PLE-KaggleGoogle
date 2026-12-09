# Google x Kaggle — Physical-Engineering's Last Exam (PLE)

This repository contains my workspace and custom submission harness for the **Physical-Engineering's Last Exam (PLE)** benchmark and competition.

## What's Inside

- **`my-harness/`** — My custom submission harness (`harness.py`, `serve.py`, `submission.yaml`, and generated `artifacts/`) that drives a model through each engineering task.
- **`ple/`** — The official PLE-Bench kit, evaluation tools (`eval/`, `kit/`), documentation, and sample submissions.

## What It Does

PLE is an 85-task benchmark of real-world engineering work across structural, civil, electrical, and mechanical engineering. Each task runs in an isolated container and asks for a deliverable (such as a calculation package, design review, drawing, or technical memo) that is graded by automated checks and/or an LLM rubric judge.
