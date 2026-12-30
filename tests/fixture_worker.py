"""Offline worker protocol fixture. Never used by the application launcher."""
import json
from pathlib import Path
import sys
import time


def emit(event, **data):
    print(json.dumps({"event": event, **data}), flush=True)


config = json.load(sys.stdin)
if config["operation"] == "preview":
    if config["item"]["id"] == "slow":
        time.sleep(30)
    emit("preview", url="https://cdn.example.com/test.mp4?signature=private-test-token",
         headers={"User-Agent":"Ambil test", "Cookie":"private-session=test"}, mime="video/mp4")
elif config["operation"] == "scan":
    if "v=scan-slow" in config["url"]:
        time.sleep(30)
    emit("meta", title="Playlist pengujian", platform=config["platform"])
    for index in range(3):
        time.sleep(.025)
        emit("item", item={"id": f"test{index}", "media_id": str(index),
                          "title": f"Video uji {index}", "url": f"https://www.youtube.com/watch?v=test{index}",
                          "platform": "YouTube", "available": True, "duration": 5, "thumbnail": None})
        if "v=scan-idle" in config["url"]:
            time.sleep(30)
    emit("done", count=3, limited=False)
else:
    for item in config["items"]:
        emit("start", item_id=item["id"])
        if config.get("auth", {}).get("browser") == "safari":
            time.sleep(30)
        time.sleep(.05)
        if item["id"] == "test1" and config.get("auth", {}).get("browser") != "firefox":
            emit("item_error", item_id=item["id"], message="Kegagalan uji yang disengaja.")
            continue
        path = Path(config["download_dir"]) / (item["id"] + ".mp4")
        path.write_bytes(b"TEST FIXTURE VIDEO\x00\x01")
        emit("progress", item_id=item["id"], progress=50, speed=4096, eta=1)
        emit("file", item_id=item["id"], files=[path.name])
    emit("done")
