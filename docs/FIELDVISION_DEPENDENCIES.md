# FIELDVISION dependency model

The canonical workspace is `/mnt/ssd/aitrader` on fieldvision. The reproducible active development install is:

```bash
cd /mnt/ssd/aitrader
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip setuptools wheel
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pip install -e .
```

`requirements-base.txt` is the single pinned runtime/research base. `requirements-paper.txt` and `requirements-research.txt` inherit it; `requirements-dev.txt` adds tests and development tools. `requirements.txt` remains a compatibility entry point to the development target.

The active numerical stack is NumPy 1.26.4, Pandas 2.3.3, SciPy 1.17.1, and Statsmodels 0.14.6. TA-Lib is not required by the active paper/research/discovery modules and is isolated in `requirements-legacy-ta-lib.txt` for legacy Backtrader strategies that explicitly use `bt.talib`.

The archived TLT semantics-only environment remains separate via `requirements-tlt-semantics.txt`; it must not constrain the active paper/research environment. Local virtualenvs, recovery material, generated responses, credentials, and bulk runtime data are not Git artifacts.
