import threading
import time
import webbrowser
import uvicorn

from cine_purge.config import SERVER_HOST, SERVER_PORT


def _open_browser() -> None:
    time.sleep(1.0)
    webbrowser.open(f"http://{SERVER_HOST}:{SERVER_PORT}")


if __name__ == "__main__":
    threading.Thread(target=_open_browser, daemon=True).start()
    uvicorn.run("cine_purge.server:app", host=SERVER_HOST, port=SERVER_PORT, reload=False)
