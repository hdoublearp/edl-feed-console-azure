"""Azure Functions entry point: one HTTP function for the console and its API, an hourly
timer that removes expired entries, and a five-minute timer that keeps imported and ASN
feeds up to date and stores the feed metrics. All logic is in the edl package."""
import logging
import urllib.parse

import azure.functions as func

from edl import api

app = func.FunctionApp(http_auth_level=func.AuthLevel.ANONYMOUS)  # sign-in is enforced by App Service Authentication


@app.route(route="{*path}", methods=["GET", "POST"])
def console(req: func.HttpRequest) -> func.HttpResponse:
    path = req.route_params.get("path") or ""
    if req.params:
        path += "?" + urllib.parse.urlencode(dict(req.params))
    status, headers, body = api.handle(req.method, path, dict(req.headers), req.get_body())
    return func.HttpResponse(body=body, status_code=status, headers=headers)


@app.timer_trigger(schedule="0 7 * * * *", arg_name="timer", run_on_startup=False)
def prune(timer: func.TimerRequest) -> None:
    try:
        api.run_prune()
    except Exception:
        logging.getLogger("edl").exception("Hourly prune failed")
        raise


@app.timer_trigger(schedule="0 */5 * * * *", arg_name="timer", run_on_startup=False)
def refresh(timer: func.TimerRequest) -> None:
    try:
        api.run_refresh()
    except Exception:
        logging.getLogger("edl").exception("Refreshing imported and ASN feeds failed")
        raise
