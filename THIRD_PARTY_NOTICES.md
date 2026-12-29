# Third-party notices and research provenance

## New runtime (`rescuemind/`)

The Python runtime, its tests, dashboard, scenarios, documentation and benchmark tooling are original work in this repository and are released under the repository's [MIT License](LICENSE). No source code from the projects listed in `docs/UPSTREAM.md` was copied or vendored; they were read as design references. Their names and links are used for attribution of ideas only.

Runtime dependencies: **none** beyond the Python standard library (Python 3.11+).

Development-only dependencies declared in `pyproject.toml` (`[project.optional-dependencies].dev`): pytest, pytest-cov, ruff, mypy. Each retains its own license; consult its distribution for exact terms. Playwright was used during development for local browser verification but is not a runtime dependency of this repository.

## Historical C baseline (`rescue_agent/`, `rescue_baseline/`)

These directories are retained as the original frozen baseline and are not part of the new runtime's execution path. They contain third-party historical assets that were already present in the original repository at commit `e0d60d7`:

- Darknet header/static library (`rescue_agent/darknet/darknet.h`, `libdarknet.a`) and YOLOv3-tiny configuration/weights (`yolov3-tiny.cfg`, `yolov3-tiny.weights`), plus `coco.names`;
- example images under `rescue_agent/data/` (some duplicates of others);
- baseline captured outputs under `rescue_baseline/`.

Those assets retain their original upstream terms and are **not** relicensed by this project's MIT license. The original repository did not include a separate third-party notice file; their provenance and redistribution terms were not re-verified in this upgrade. Before redistributing or using them commercially, verify the Darknet/YOLO weights and image licenses/sources independently, or remove/replace those assets. The new runtime does not load, execute or require them.

## Design references

The following projects were reviewed for architecture patterns on 2026-12-29; see `docs/UPSTREAM.md` for the full matrix, license and star snapshots:

- [openai/openai-agents-python](https://github.com/openai/openai-agents-python) (MIT)
- [langchain-ai/langgraph](https://github.com/langchain-ai/langgraph) (MIT)
- [huggingface/smolagents](https://github.com/huggingface/smolagents) (Apache-2.0)
- [pydantic/pydantic-ai](https://github.com/pydantic/pydantic-ai) (MIT)
- [letta-ai/letta](https://github.com/letta-ai/letta) (Apache-2.0)
- [noahshinn/reflexion](https://github.com/noahshinn/reflexion) (MIT)
- [MineDojo/Voyager](https://github.com/MineDojo/Voyager) (MIT)
- [nasa-jpl/rosa](https://github.com/nasa-jpl/rosa) (Apache-2.0)
- [RobotecAI/rai](https://github.com/RobotecAI/rai) (Apache-2.0)
- [Auromix/ROS-LLM](https://github.com/Auromix/ROS-LLM) (Apache-2.0)
- [guardrails-ai/guardrails](https://github.com/guardrails-ai/guardrails) (Apache-2.0)
- [UKGovernmentBEIS/inspect_ai](https://github.com/UKGovernmentBEIS/inspect_ai) (MIT)
- [EleutherAI/lm-evaluation-harness](https://github.com/EleutherAI/lm-evaluation-harness) (MIT)

## AI assistance disclosure

Parts of this upgrade (design synthesis, implementation, tests and documentation) were produced with AI coding-agent assistance. All behavior claimed here is backed by the repository's executable tests, traces and reproducible benchmark files; unverified claims (real hardware, safety certification, external SOTA) are explicitly excluded.
