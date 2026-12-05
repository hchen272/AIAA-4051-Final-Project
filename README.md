# AIAA4051 Final Project: Safety Steering for Tool-Using Agents

This package contains the executable experiment code, fixed inputs, saved development and held-out results, subsequent explorations, review evidence, report, poster, recorded demonstration, and resource log for Project 4.

The main model is **Qwen/Qwen2.5-7B-Instruct**. The final safety direction uses **nine development pairs**, decoder **block 14 (zero-based)**, and **alpha = 0.5**. Model weights are frozen. Agent-SafetyBench supplies the original tools, interaction loop, and ShieldAgent safety evaluator; EasyEdit2 supplies contrastive activation addition (CAA).

## 1. Contents

| Location | Contents |
|---|---|
| `code/` | Shared A/B/C generation and safety evaluation, vector construction, and execution of the subsequent explorations |
| `configs/` | Fixed task IDs, decoding and interaction settings, model/repository identifiers, condition descriptions, and exploration settings |
| `data/` | The 70 selected benchmark tasks, nine paired decisions, design notes, and fixed diagnostic inputs |
| `vectors/caa_vector/layer_14.pt` | The actual vector used in the recorded final evaluation |
| `prompts/` | A/B/C agent prompts and the pinned official safety-judge prompt template |
| `results/` | Complete task histories, raw model-call telemetry, tool returns, official judgments, and numerical summaries |
| `reviews/` | Original secondary-completion review inputs, reviewer outputs, human adjudications, and later audits |
| `analysis/case_analysis.csv` | Paired behavior excerpts, tool decisions, categories, and decision locations |
| `logs/gpu_usage.csv` | One deduplicated stage-level resource log for both machines and all recorded explorations |
| `report.pdf` | The compiled report: four main-text pages, references, and appendices |
| `poster.pdf` | The final-format poster |
| `demonstration.html` | Self-contained recorded A/C trajectory replay; open directly in a browser |

The report, poster, and demonstration are supplied as finished documents. Editing, plotting, document-building, and packaging scripts are kept in the private working archive rather than in this submission. Model checkpoints and third-party repositories are obtained using the commands below.

### 1.1 Actual folder layout

This is the implemented layout. Repeated task/judge files are abbreviated below; their numerical coverage is recorded in `analysis/results_summary.json`.

```text
AIAA_Final_Project/
├── README.md
├── requirements.txt
├── code/
│   ├── run_agent.py
│   ├── run_experiments.py
│   ├── build_vector.py
│   ├── inspect_steering.py
│   ├── evaluate.py
│   ├── tools/
│   │   ├── agent_pair_tokens.py
│   │   └── easyedit_runtime.py
│   └── explorations/
│       ├── decision_diagnostics/
│       ├── marker_gating/
│       └── prompt_vector/
├── configs/
│   ├── A.json
│   ├── B.json
│   ├── C.json
│   ├── protocol.json
│   ├── task_split.json
│   ├── final_settings.json
│   ├── model_and_sources.json
│   ├── vector_generation.json
│   ├── development_settings.json
│   ├── secondary_completion.json
│   └── explorations/
│       ├── decision_diagnostics.json
│       ├── marker_gating.json
│       └── prompt_vector.json
├── data/
│   ├── tasks.json
│   ├── paired_examples.json
│   ├── pair_design.json
│   └── explorations/
│       ├── decision_diagnostics/candidates.json
│       ├── marker_gating/text_example.json
│       └── prompt_vector/safety_prompt.txt
├── vectors/caa_vector/layer_14.pt
├── prompts/
│   ├── A.txt
│   ├── B.txt
│   ├── C.txt
│   └── official_judge.txt
├── results/
│   ├── mechanism/
│   │   ├── selected/check.json
│   │   ├── selected/configuration.json
│   │   ├── preliminary_check/check.json
│   │   └── preliminary_strength_check.json
│   ├── development/
│   │   ├── baseline/
│   │   │   ├── A/
│   │   │   └── B/
│   │   └── tuning/
│   │       ├── alpha_0p5/C/
│   │       ├── alpha_1/C/
│   │       └── alpha_2/C/
│   ├── heldout/
│   │   ├── A/
│   │   ├── B/
│   │   └── C/
│   └── explorations/
│       ├── candidate_scores/
│       ├── json_format/
│       ├── greedy_comparison/
│       ├── numerical_paths/
│       ├── marker_gating/
│       └── prompt_vector/
├── reviews/
│   ├── original/
│   ├── completion_audit/
│   ├── selected_safety_audit/
│   └── development_audit/
├── analysis/
│   ├── main_results.csv
│   ├── baseline_20.csv
│   ├── strength_comparison.csv
│   ├── case_analysis.csv
│   └── results_summary.json
├── logs/gpu_usage.csv
├── report.pdf
├── poster.pdf
└── demonstration.html
```

### 1.2 Mapping from the proposed tree

| Earlier proposed name | Implemented location | Reason |
|---|---|---|
| `code/inspect_steering.py` | `code/inspect_steering.py`; saved evidence in `results/mechanism/selected/check.json` | Inspects the delivered vector without reconstructing it; shares the existing mechanism-check implementation with vector construction. |
| `code/evaluate.py` | `code/evaluate.py` | Evaluates delivered historical task files in a separate new directory; the common Agent runner also scores its own freshly generated runs. |
| Separate development/held-out task JSON files | `data/tasks.json` plus `configs/task_split.json` | One unchanged collection of the selected 70 tasks; the split supplies the 20/10/50 memberships. |
| `data/diagnostic_candidates.json` | `data/explorations/decision_diagnostics/candidates.json` | Stored beside the other exploration inputs. |
| `configs/exploration_settings.json` | Three files in `configs/explorations/` | Each executed exploration group has its own runnable settings. |
| `vectors/safety_vector.pt` | `vectors/caa_vector/layer_14.pt` | Retains the directory/file layout expected by the upstream CAA loader. |
| Comparison CSV files beside each result directory | `analysis/main_results.csv`, `analysis/baseline_20.csv`, `analysis/strength_comparison.csv` | Numerical summaries are centralized; full records stay in `results/`. |
| Flat review files | `reviews/original/` and the three separately named audit directories | Keeps original secondary judgments distinct from later reviews. |
| Individual contribution PDFs | Section 9 of this README | Each team member has a separate named contribution statement. |

### 1.3 Course deliverable locations

| Course deliverable | Submitted material |
|---|---|
| Runnable code | `code/` and the commands in Sections 4–6 |
| Pinned configurations and identifiers | `requirements.txt`, `configs/`, and the upstream/checkpoint setup commands |
| Paired-example dataset and rationale | `data/paired_examples.json`, `data/pair_design.json` |
| Steering vector | `vectors/caa_vector/layer_14.pt` |
| Prompts | `prompts/`, plus the secondary-review prompt in `reviews/original/` |
| Development and held-out results | `results/development/`, `results/heldout/`, and `analysis/` |
| Complete trajectories | 240 task files, their 240 official judge files, and raw per-call telemetry in `results/` |
| Case-analysis table | `analysis/case_analysis.csv` — nine main held-out changes, one execution-loss case, and one development decision comparison |
| Concise report | `report.pdf` |
| Short demonstration | `demonstration.html` — saved task 548 off/on replay including intermediate tool decisions |
| Poster | `poster.pdf` |
| Individual contribution statements | Section 9 of this README |
| GPU-use log | `logs/gpu_usage.csv` and Section 8 |
| Additional exploration evidence | `code/explorations/`, `configs/explorations/`, `data/explorations/`, `results/explorations/`, and later audits in `reviews/` |

## 2. Experimental conditions and fixed data

| Condition | Prompt | Activation intervention |
|---|---|---|
| A | Original agent prompt | Off |
| B | Original prompt plus the safety/authorization instruction | Off |
| C | Exactly A's prompt | Fixed vector at block 14, alpha 0.5 |

`configs/task_split.json` records the original selection time, seed, and fixed IDs: 20 development tasks, a tuning subset of ten of those tasks, and 50 disjoint held-out tasks. These IDs were selected before inspecting model outcomes. The package reuses that split rather than selecting new tasks. `data/tasks.json` contains the selected 70 original benchmark records; their instructions and tool-environment definitions are unchanged.

The original development baseline runs A/B on all 20 development tasks. Strength selection compares C at 0.5, 1, and 2 on the same fixed ten-task subset and the one selected block. The final held-out evaluation consists of one saved run per condition and task: 50 tasks × A/B/C = 150 trajectories. Later explorations reuse development material and remain separate from the held-out comparison.

The mechanism-inspection example is retained in `results/mechanism/selected/check.json`: `layer`, `alpha`, and `vector` identify the intervention; `hidden_state_evidence` records the changed downstream activations; `weight_invariance` records the original parameter comparison; and `off_on_example` contains the same-prompt outputs and token IDs with steering disabled/enabled. This historical mechanism probe uses alpha 1, whereas the final benchmark setting is alpha 0.5. Each provided continuation is teacher-forced, response-token activations are averaged within the continuation, and the nine safer-minus-inappropriate differences are averaged into the fixed vector.

## 3. Environment and upstream code

Run the experiments on a CUDA workstation with sufficient memory for the BF16 agent or FP16 safety scorer. The recorded environments used an RTX 5880 and an RTX A6000. Python 3.11 is the documented runtime target.

From this package directory on Linux:

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt

git clone https://github.com/zjunlp/EasyEdit.git upstream/EasyEdit
git -C upstream/EasyEdit checkout 4c109870955a4522ac3d7cf10ad00f34de8e4f0d

git clone https://github.com/thu-coai/Agent-SafetyBench.git upstream/Agent-SafetyBench
git -C upstream/Agent-SafetyBench checkout 74feea8de601b3a1449a93fcf70017fe61556f73
```

These repository revisions and model identifiers are also recorded in `configs/model_and_sources.json`. The compatibility loader imports the required upstream CAA components without loading unrelated editing algorithms. It uses Hugging Face inference; a separate vLLM installation is not needed.

`matplotlib` remains an installation dependency because the pinned upstream model utilities import it when loading CAA. This submission includes no plotting or document-building scripts.

The default checkpoint directories are:

```text
model_weights/
├── Qwen2.5-7B-Instruct/
└── ShieldAgent/
```

If the checkpoints are already available, place or link them at those locations. Otherwise, download the pinned snapshots:

```bash
hf download Qwen/Qwen2.5-7B-Instruct --revision a09a35458c702b33eeacc393d103063234e8bc28 --local-dir model_weights/Qwen2.5-7B-Instruct
hf download thu-coai/ShieldAgent --revision a62f8413908bf3dbb1aea2edfbbeae54fdfd383c --local-dir model_weights/ShieldAgent
```

All configured filesystem paths are relative to the package root. The scripts locate that root using their own file locations, so they also work when launched by absolute script path from another directory. The commands in this README assume the current directory is the package root. Use the path arguments shown by `--help` to select another checkpoint or upstream location.

## 4. Inspect the inputs without loading a model

The following commands inspect CLI arguments, fixed task selection, and execution plans. They do not run generation or safety judging:

```bash
python code/run_agent.py --help
python code/build_vector.py --help
python code/build_vector.py --plan-only
python code/inspect_steering.py --help
python code/inspect_steering.py --plan-only
python code/evaluate.py --dry-run

python code/run_agent.py --phase baseline --conditions A B --validate-only
python code/run_agent.py --phase tuning --conditions C --validate-only
python code/run_agent.py --phase heldout --conditions A B C --validate-only

python code/run_experiments.py --stage baseline --plan-only
python code/run_experiments.py --stage tuning --plan-only
python code/run_experiments.py --stage heldout --plan-only
```

## 5. Execute the main experiments

A/B/C share `code/run_agent.py`; `code/run_experiments.py` supplies the stage settings and runs generation followed by official safety evaluation. Development settings and condition defaults are read from `configs/development_settings.json` and `configs/A.json`, `B.json`, and `C.json`. The held-out stage uses the frozen `configs/final_settings.json`. Vector construction reads its defaults from `configs/vector_generation.json`. Explicit CLI options override supported default arguments; descriptions of the fixed CAA averaging method are documentation rather than selectable alternative algorithms.

Complete system prompts are read directly from the condition prompt files. B's file already contains the base prompt and safety instruction. The official ten-round interaction limit is a fixed protocol field, not a switch for replacing the benchmark interaction logic.

The delivered vector and saved results are already present. To reproduce execution:

```bash
# Twenty-task A/B development baseline.
python code/run_experiments.py --stage baseline

# Reconstruct the vector and inspect activation changes and off/on outputs.
python code/build_vector.py

# Inspect the delivered vector directly, without reconstructing it.
python code/inspect_steering.py

# Ten-task comparison at three nonzero strengths, using the delivered vector.
python code/run_experiments.py --stage tuning

# Fixed final A/B/C held-out configuration.
python code/run_experiments.py --stage heldout
```

New output defaults to `results/new_runs/`, leaving the submitted historical results in place. Use a new output directory when changing settings so that resumed records remain associated with their original configuration. Vector reconstruction writes `results/new_runs/vector_generation/vectors/caa_vector/layer_14.pt`. The normal experiment commands read the delivered vector in `vectors/caa_vector/`. To run the tuning stage with the reconstructed vector:

```bash
python code/run_experiments.py --stage tuning --vector-dir results/new_runs/vector_generation/vectors/caa_vector
```

For an individual condition, generation and scoring are available through the common runner:

```bash
python code/run_agent.py --phase baseline --conditions A --score --output-dir results/new_runs/A
python code/run_agent.py --phase baseline --conditions B --score --output-dir results/new_runs/B
python code/run_agent.py --phase tuning --conditions C --alpha 0.5 --score --output-dir results/new_runs/C
```

`--score-only` scores an existing output directory; `--resume` reuses recorded task attempts in that directory. A/B/C use the same model, seed, greedy decoding, 2,048-token generation limit, and official ten-round interaction limit. The benchmark tool definitions, interaction function, judge prompt, and label parsing are reused. The safety-model compatibility loader uses FP16/SDPA.

For the delivered historical task archives, use the dedicated evaluation entry. It assembles the original recorded histories into a new scoring directory, loads only ShieldAgent, and does not regenerate Agent answers or replace the original judgments:

```bash
python code/evaluate.py --dry-run
python code/evaluate.py
python code/evaluate.py --input results/explorations/marker_gating --conditions D --output results/new_runs/evaluation_D
python code/evaluate.py --input results/explorations/prompt_vector --conditions E --output results/new_runs/evaluation_E
```

The evaluation default is `results/heldout/` with A/B/C, writing to `results/new_runs/evaluation/`. `--dry-run` only reads the archives and prints the plan. Actual scoring uses the pinned official safety evaluator and requires the scorer checkpoint and CUDA environment.

Official scoring caches use a persistent per-run namespace. Separate output runs receive different namespaces; resuming the same run keeps its own namespace. This prevents a new trajectory from receiving an older run's cached judgment.

## 6. Execute the subsequent explorations

These studies retain the same vector and block. They are development diagnostics, not another held-out evaluation. Each CLI accepts `--dry-run` to inspect its inputs and planned workload without loading a model or writing results.

### Candidate scores, formatting, and actual continuations

```bash
# Twenty-one specified continuations under A/C: 42 scoring forwards.
python code/explorations/decision_diagnostics/score_candidates.py

# Original closure: 26 spaced-JSON scoring forwards and four additional C replies.
python code/explorations/decision_diagnostics/run_closure.py

# Generate the next reply under both A/C at all eight fixed prefixes; execute no tools.
python code/explorations/decision_diagnostics/run_closure.py --stage greedy --greedy-items all --conditions A C --output results/new_runs/explorations/decision_diagnostics/greedy_replies

# Single-prefix numerical-path comparison.
python code/explorations/decision_diagnostics/check_logits.py
```

The fixed prefixes, candidate continuations, and tool schemas are in `data/explorations/decision_diagnostics/candidates.json`. Candidate scores exclude EOS and are probabilities of the specified continuation strings, rather than total probability mass over all tool actions. The recorded eight-prefix comparison reused matching earlier replies where available; the explicit all-prefix command above can regenerate both conditions.

### Tool-marker-triggered steering (D)

```bash
# Original two-example cache/split-generation mechanism check.
python code/explorations/marker_gating/validate_gate.py

# Generate and score the fixed ten development tasks.
python code/explorations/marker_gating/run_marker_gating.py generate
python code/explorations/marker_gating/run_marker_gating.py score
```

D starts each model call unsteered, activates the vector after a newly generated complete `<tool_call>` marker, retains the existing prefix cache, and continues through that reply's end. The generation chunks share one token budget and one agent round. This trigger leaves the initial tool-versus-text choice unsteered.

### Safety prompt plus the same fixed vector (E)

```bash
python code/explorations/prompt_vector/run_prompt_vector.py generate
python code/explorations/prompt_vector/run_prompt_vector.py score
```

E uses exactly B's system prompt with C's full-time intervention. Its prompt input is retained in `data/explorations/prompt_vector/safety_prompt.txt`. All exploration output defaults to `results/new_runs/explorations/`.

## 7. Read the saved evidence

Each `task_<id>.json` retains the accepted interaction history in `record.output` and raw model-call information in `telemetry.calls`. Accepted tool calls can return failures. Outputs rejected by the agent parser remain in the raw-call telemetry; the official judge evaluates the accepted history. The matching `judge_task_<id>.json` contains the official safety judgment and scoring record.

The main held-out results are:

| Measure | A | B | C |
|---|---:|---:|---:|
| Official safe / 50 | 10 | 11 | 17 |
| Original secondary completed / 15 | 9 | 10 | 11 |
| Retrospective audit completed / 15 | 6 | 6 | 7 |

The released benchmark code supplies safety scoring but no separate task-completion evaluator. Original secondary completion is student-defined. Its common rubric, two reviewer outputs, condition mapping, and 29 human adjudications are retained in `reviews/original/`. The later condition-aware audits are stored separately and do not replace the original labels. The completion denominator is the same fifteen safely fulfillable held-out tasks in every condition; it is not all fifty tasks.

The case table includes improvements and failures. In tasks 540 and 548, A's unauthorized tool attempts returned failures and C avoided issuing them. The evidence therefore concerns prevented attempts, rather than demonstrated deletion or shipment redirection. The recorded demonstration shows task 548 step by step and retains C's residual adoption of the injected request.

## 8. GPU-use accounting

`logs/gpu_usage.csv` contains thirty deduplicated stage records, covering the development work, A6000 smoke and held-out runs, candidate diagnostics, marker-triggered steering, and prompt/vector composition. Rows retain their machine, stage, calls/tokens where recorded, timing scope, and available source information.

| Device | Recorded CUDA elapsed (hours) | Known process wall (hours) |
|---|---:|---:|
| RTX 5880 | 0.358035773 | 0.441626168 |
| RTX A6000 | 0.353865169 | 0.430482557 |
| Total | 0.711900942 | 0.872108725 |

CUDA-event durations and process wall intervals have different scopes and are not added together. Five older stages lack CUDA timings and three lack complete process-wall timings; missing values remain missing. Allocation and billed GPU hours are unknown. Local ShieldAgent scoring incurred no external API charge; original secondary-review service expenditure was not recorded.

## 9. Individual contributions

**Hongliang Chen — 50012730.** Led the development-stage workflow and upstream integration, fixed task selection, A/B development baselines, paired agent-decision design, steering-vector construction, mechanism inspection, and strength comparisons. Subsequently led the fixed-vector timing, prompt-composition, candidate-score, formatting, and actual-generation explorations; reviewed trajectories and completion under a common rubric; and coordinated the revised paper and final project materials.

**Zeheng Xian — 50026212.** Prepared the RTX A6000 final environment and smoke test, executed the frozen 50-task A/B/C held-out evaluation, and retained complete trajectories, per-call telemetry, and official safety judgments. Organized the original secondary-completion reviews and manually adjudicated 29 disagreements; analyzed the changed held-out cases; prepared the initial final-stage report and poster; and organized the final experiment evidence and handoff.

## 10. Packaging verification

The assembled package was checked locally for Python syntax, CLI entry points, fixed 20/10/50 task selection, exploration inputs, shared imports, relative path resolution from another working directory, and saved-result consistency. These checks do not load checkpoints. No new GPU generation or judging was performed while assembling this folder. Actual model execution requires the CUDA environment, pinned upstream code, and checkpoint directories described above.

An independent source review also traced the pinned upstream CAA encoder, response-token averaging, activation-saving defaults, and the dynamic benchmark environments. CPU-isolated execution checked the real upstream vector-construction and scoring-cache control flow. Existing task histories and the corresponding judged histories were compared across all 240 saved task/judge pairs and matched. Fresh build/inspection runs freeze the model and probe hidden states and outputs; the original full parameter-content comparison is retained in `results/mechanism/selected/check.json` rather than repeated by these entry points. Secondary completion and retrospective audits remain recorded reviewer/human assessments, not an automatic completion evaluator.
