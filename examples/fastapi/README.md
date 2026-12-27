# Catch an HTML login page returning HTTP 200

This optional example uses FastAPI inside its own virtual environment so
FastAPI dependencies stay out of the repository root. Run both terminals from
the repository root.

## Setup

Create a virtual environment inside `examples/fastapi/` and install the
dependencies:

```sh
python3 -m venv examples/fastapi/.venv
source examples/fastapi/.venv/bin/activate
pip install -r examples/fastapi/requirements.txt
