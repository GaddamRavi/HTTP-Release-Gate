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
```

## Start the local server

In the first terminal (with the virtual environment activated), start the server
on localhost and leave it running:

```sh
uvicorn app:app --app-dir examples/fastapi --host 127.0.0.1 --port 8000
```

## Run the checks

In the second terminal (from the repository root), run both checks against the
running server:

```sh
python3 release_check.py --port 8000 --work /products --require-key products --samples 20 --min-pct 100 --max-p95-ms 250
echo "EXIT=$?"
```

Expected result: `/products` passes (`Decision PASS`) and exits `0` because it
returns valid JSON containing `{"products": []}`.

```sh
python3 release_check.py --port 8000 --work /login --require-key products --samples 20 --min-pct 100 --max-p95-ms 250
echo "EXIT=$?"
```

Expected result: `/login` is blocked (`Decision BLOCK`) and exits `1` because
it returns HTML instead of JSON with the required `products` key.

## Cleanup

Press `Ctrl+C` in the first terminal to stop the server, then deactivate and
remove the virtual environment:

```sh
deactivate
rm -rf examples/fastapi/.venv
```
