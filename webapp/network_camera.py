"""Read one local RTSP camera and retain only the latest preview frame."""

from datetime import datetime, timezone
import io
from ipaddress import IPv4Address, IPv4Network
import re
import secrets
import threading
import time
from urllib.parse import quote, unquote

import av
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field, SecretStr


router = APIRouter(prefix="/api/network-camera", tags=["network camera"])
LOCAL_NETWORKS = tuple(IPv4Network(network) for network in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16",
))
UNCACHED = {"Cache-Control": "no-store", "Cross-Origin-Resource-Policy": "same-origin"}


class CameraInput(BaseModel):
    address: IPv4Address
    port: int = Field(default=554, ge=1, le=65535)
    channel: int | None = Field(default=None, ge=1)
    stream_path: str | None = Field(default=None, max_length=1024, repr=False)
    username: str = Field(min_length=1, max_length=128)
    password: SecretStr = Field(min_length=1, max_length=256)

    def rtsp_url(self):
        if not any(self.address in network for network in LOCAL_NETWORKS):
            raise HTTPException(422, "请输入局域网内摄像头的 IPv4 地址。")
        if self.stream_path is None:
            target = f"/Streaming/Channels/{self.channel or 101}"
        else:
            if self.channel is not None:
                raise HTTPException(422, "请选择通道编号或自定义取流路径。")
            path = self.stream_path
            decoded = unquote(path)
            if (not path.startswith("/") or decoded.startswith("//") or "#" in path or "\\" in decoded
                    or any(ord(char) < 32 or ord(char) == 127 for char in decoded)
                    or re.search(r"%(?![0-9a-fA-F]{2})", path)):
                raise HTTPException(422, "取流路径须以单个 / 开头，可包含设备的查询参数。")
            # Append the origin-relative target to the validated address. Never resolve it as a new URL.
            target = quote(path, safe="/?&=:+,@!$'()*;%-._~")
        username = quote(self.username, safe="")
        password = quote(self.password.get_secret_value(), safe="")
        return f"rtsp://{username}:{password}@{self.address}:{self.port}{target}"


class CameraPreview:
    def __init__(self, config):
        self.config = config
        self.token = secrets.token_urlsafe(24)
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.last_client = time.monotonic()
        self.frame = None
        self.failure = None
        self.worker = threading.Thread(target=self.read, args=(config.rtsp_url(),), daemon=True)

    def read(self, url):
        sequence = 0
        next_frame = 0.0
        message = "摄像头视频流已结束，请重新连接。"
        try:
            with av.open(url, format="rtsp", timeout=(9.0, 5.0),
                         options={"rtsp_transport": "tcp", "allowed_media_types": "video",
                                  "protocol_whitelist": "rtsp,tcp,rtp"}) as stream:
                for frame in stream.decode(video=0):
                    now = time.monotonic()
                    with self.lock:
                        idle = now - self.last_client > 25
                    if self.stop.is_set() or idle:
                        return
                    if now < next_frame:
                        continue
                    received_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
                    image = frame.to_image()
                    image.thumbnail((1280, 960))
                    buffer = io.BytesIO()
                    image.save(buffer, format="JPEG", quality=85)
                    sequence += 1
                    with self.lock:
                        self.frame = (sequence, buffer.getvalue(), received_at)
                    next_frame = now + 0.125
        except av.error.HTTPUnauthorizedError:
            message = "摄像头拒绝认证，请核对设备用户名和密码。"
        except av.error.ExitError:
            message = "读取摄像头超时，请检查网线、IP 和码流设置。"
        except Exception:
            # Decoder exceptions may embed the full credential-bearing RTSP URL.
            message = "未能读取视频流，请检查摄像头地址、端口和所选码流。"
        finally:
            with self.lock:
                self.failure = message
                self.frame = None
                self.config = None


active_preview = None
preview_lock = threading.Lock()


@router.post("", status_code=202, openapi_extra={"requestBody": {
    "required": True, "content": {"application/json": {"schema": CameraInput.model_json_schema()}}
}})
async def start_preview(request: Request, response: Response):
    global active_preview
    # Validation errors can contain the original input, including credentials in custom queries.
    try:
        config = CameraInput.model_validate(await request.json())
    except ValueError:
        raise HTTPException(422, "请核对地址、端口、通道或取流路径以及设备登录信息。") from None
    config.rtsp_url()
    with preview_lock:
        if active_preview is not None and active_preview.worker.is_alive():
            raise HTTPException(409, "已有网络摄像头预览正在运行或断开中，请稍后再试。")
        preview = CameraPreview(config)
        preview.worker.start()
        active_preview = preview
    response.headers.update(UNCACHED)
    return {"id": preview.token}


def get_preview(session_id):
    with preview_lock:
        preview = active_preview
        if preview is None or preview.token != session_id:
            raise HTTPException(404, "预览会话已结束，请重新连接。")
        return preview


@router.get("/{session_id}/frame")
def preview_frame(session_id: str, after: int = Query(0, ge=0)):
    preview = get_preview(session_id)
    with preview.lock:
        preview.last_client = time.monotonic()
        frame, failure = preview.frame, preview.failure
    if failure is not None or preview.stop.is_set():
        raise HTTPException(503, failure or "预览已断开。", headers=UNCACHED)
    if frame is None or frame[0] <= after:
        return Response(status_code=204, headers=UNCACHED)
    sequence, content, received_at = frame
    return Response(content, media_type="image/jpeg",
                    headers={**UNCACHED, "X-Camera-Frame": str(sequence), "X-Frame-Received-At": received_at})


@router.delete("/{session_id}", status_code=204)
def stop_preview(session_id: str):
    get_preview(session_id).stop.set()
    return Response(status_code=204, headers=UNCACHED)
