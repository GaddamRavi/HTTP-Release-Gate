from fastapi import FastAPI
from fastapi.responses import HTMLResponse

app = FastAPI()


@app.get("/ready")
def ready():
    return {"status": "ok"}


@app.get("/products")
def products():
    return {"products": []}


@app.get("/login", response_class=HTMLResponse)
def login():
    return "<html><body><h1>Login</h1></body></html>"
