from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.router import api

app = FastAPI(title="PayLink API", description="Wallet and bill-payment API for PayLink.", version="1.1.0")
app.include_router(api)

@app.exception_handler(StarletteHTTPException)
async def http_error_handler(request: Request, exc: StarletteHTTPException):
    return JSONResponse(status_code=exc.status_code, headers=exc.headers,
                        content={"error": {"status": exc.status_code, "message": str(exc.detail)}})

@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    errors = [{"field": ".".join(str(part) for part in item.get("loc", [])[1:]),
               "message": item.get("msg", "Invalid value")} for item in exc.errors()]
    return JSONResponse(status_code=422,
                        content={"error": {"status": 422, "message": "Request validation failed", "details": errors}})

@app.get("/", tags=["system"])
def root():
    return {"message": "Welcome to PayLink API", "status": "running"}

@app.get("/health", tags=["system"])
def health_check():
    return {"status": "healthy"}
