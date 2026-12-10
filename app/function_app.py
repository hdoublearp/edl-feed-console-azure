"""Azure Functions entry point: one HTTP function for the console and its API, and an
hourly timer that removes expired entries. All logic is in the edl package."""
import logging

import azure.functions as func

from edl import api

app = func.FunctionApp(http_auth_level=func.AuthLevel.ANONYMOUS)  # sign-in is enforced by App Service Authentication


@app.route(route="{*path}", methods=["GET", "POST"])
def console(req: func.HttpRequest) -> func.HttpResponse:
    status, headers, body = api.handle(req.method, req.route_params.get("path") or "", dict(req.headers), req.get_body())
    return func.HttpResponse(body=body, status_code=status, headers=headers)


@app.timer_trigger(schedule="0 7 * * * *", arg_name="timer", run_on_startup=False)
def prune(timer: func.TimerRequest) -> None:
    try:
        api.run_prune()
    except Exception:
        logging.getLogger("edl").exception("Hourly prune failed")
        raise
