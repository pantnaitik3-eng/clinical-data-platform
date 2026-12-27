Follow docs/BUILD_PLAN.md exactly. Python 3.11+, DuckDB, FastAPI, pytest.
Small pure functions, type hints, short docstrings. Parameterised SQL only.
Never hardcode patient IDs, answers, keys or data paths.
Never print or write raw identifiers, including in logs and errors.
Build one step at a time, with tests. Do not add features not in the plan.
Ask if the real data disagrees with the plan.
