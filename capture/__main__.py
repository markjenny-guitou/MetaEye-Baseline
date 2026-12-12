"""Local operator entry point: python -m capture --help."""

import argparse
from datetime import datetime, timezone
from getpass import getpass
import json
import os
from pathlib import Path
import sys

from .queue import SegmentQueue, capture_metadata


def arguments():
    parser = argparse.ArgumentParser(description="MetaEye 单摄像头录像与自动建库")
    commands = parser.add_subparsers(dest="command", required=True)
    live = commands.add_parser("live", help="录制并自动建库，默认持续到手动停止")
    record = commands.add_parser("record", help="只录制入队，之后可以运行 worker 补索引")
    worker = commands.add_parser("worker", help="消费当前工作区的录像队列")
    reindex = commands.add_parser("reindex", help="从保留的原帧或代表图补算缺失的模型版本")
    add = commands.add_parser("add", help="把已有的本地录像复制到队列")
    commands.add_parser("status", help="查看队列和最近错误")
    commands.add_parser("retry", help="将失败的建库任务重新排队")
    for command in (live, record, add):
        command.add_argument("--camera", default="CAM-A", help="机位编号")
        command.add_argument("--modality", choices=["visible", "thermal"], default="visible")
    for command in (live, record):
        command.add_argument("--address", required=True, help="摄像机的局域网 IPv4 地址")
        command.add_argument("--port", type=int, default=554)
        stream = command.add_mutually_exclusive_group()
        stream.add_argument("--channel", type=int, help="设备通道编号（默认 101，可选 102、201 等）")
        stream.add_argument("--prompt-stream-path", action="store_true",
                            help="交互输入自定义 RTSP 路径和可选查询参数，输入内容不回显")
        command.add_argument("--username", default="admin")
        duration = command.add_mutually_exclusive_group()
        duration.add_argument("--trial", action="store_true", help="试录 10 分钟")
        duration.add_argument("--continuous", action="store_true", help="持续录制直到手动停止（默认）")
        duration.add_argument("--seconds", type=int, help="指定采集总秒数")
        command.add_argument("--segment-seconds", type=int, default=10)
        command.add_argument("--min-free-gib", type=int, default=2)
    for command in (live, worker, reindex):
        command.add_argument("--model", help="工作台登记的 ReID 模型 ID；仅有一个时自动选择")
        command.add_argument("--reid-device", choices=["auto", "cpu", "gpu"],
                             help="行人比对设备；默认使用工作台偏好（初始为 auto）")
    for command in (live, worker):
        command.add_argument("--fps", type=float, help="每秒检测帧数，默认读取工作区设置")
        command.add_argument("--confidence", type=float, help="行人检测置信度，默认读取工作区设置")
        command.add_argument("--min-width-ratio", type=float, help="行人框最小宽度占原帧宽度的比例，0 关闭")
        command.add_argument("--min-height-ratio", type=float, help="行人框最小高度占原帧高度的比例，0 关闭")
        command.add_argument("--device", choices=["cpu", "cuda"], help="行人检测设备，默认自动选择；CUDA 显存不足时改用 CPU")
    reindex.add_argument("--expected-sha", help="只允许使用指定版本的模型补算")
    worker.add_argument("--retry-failed", action="store_true", help="获得建库锁后重新排队失败录像")
    worker.add_argument("--drain", action="store_true", help="处理完当前积压后退出")
    add.add_argument("video", type=Path)
    add.add_argument("--start", type=datetime.fromisoformat, required=True, help="第一帧的带时区时间")
    return parser.parse_args()


def load_encoder(args=None, settings=None):
    from webapp.model_registry import models
    from webapp.paths import STATE
    from webapp.reid_preferences import read_preference
    from webapp.reid_runtime import load_reid
    from .settings import read_settings, select_model, with_overrides

    if settings is None:
        settings = with_overrides(read_settings(STATE), args)
    chosen = select_model(models(), settings.model)
    encoder = load_reid(chosen, getattr(args, "reid_device", None) or read_preference(STATE), STATE / "features")
    info = encoder.info
    info["model_id"] = chosen["id"]
    print(f"ReID 模型 {chosen['id']}，{info['backend']} / {info['device_name']}，"
          f"SHA-256 {info['model_sha256']}。{info.get('reason', '')}", flush=True)
    return encoder


def load_indexer(args=None):
    from functools import partial
    from webapp.paths import STATE
    from .indexer import VideoIndexer
    from .settings import read_settings, with_overrides
    import torch

    def settings_reader():
        return with_overrides(read_settings(STATE), args)

    settings = settings_reader()
    device = getattr(args, "device", None) or "auto"
    torch.set_num_threads(4)
    indexer = VideoIndexer(encoder_loader=partial(load_encoder, args), settings_reader=settings_reader,
                           device=device, fps=settings.fps, confidence=settings.confidence,
                           min_width_ratio=settings.min_width_ratio, min_height_ratio=settings.min_height_ratio)
    print(f"行人检测设备 {indexer.detector.device}", flush=True)
    return indexer


def camera_connection(args):
    from pydantic import ValidationError
    from webapp.network_camera import CameraInput

    capture_metadata(args.camera, args.modality, datetime.now(timezone.utc))
    if (args.seconds is not None and args.seconds < 1) or args.segment_seconds < 1 or args.min_free_gib < 0:
        raise ValueError("时长须为正数，最低剩余空间须为非负数。")
    stream_path = getpass("设备取流路径（以 / 开头，可带查询参数）：") if args.prompt_stream_path else None
    password = getpass("摄像机密码（仅本次连接使用）：")
    try:
        config = CameraInput(address=args.address, port=args.port, channel=args.channel, stream_path=stream_path,
                             username=args.username, password=password)
    except ValidationError:
        raise ValueError("请核对摄像机地址、端口、通道或取流路径以及设备登录信息。") from None
    config.rtsp_url()
    return config


def run(args):
    if os.getenv("METAEYE_TEAM_MODE") == "1" or os.getenv("METAEYE_PUBLIC_HOST", "").strip():
        raise ValueError("采集命令面向本机工作台，请在本地模式使用。")
    from webapp.paths import STATE

    queue = SegmentQueue(STATE / "capture")
    if args.command == "status":
        from .sessions import RecordingSessions
        sessions = RecordingSessions(queue)
        print(json.dumps(queue.status() | {"cameras": [sessions.status(c) for c in sessions.cameras()]},
                         indent=2, ensure_ascii=False))
    elif args.command == "retry":
        print(f"已重新排队 {queue.retry_failed()} 段。")
    elif args.command == "add":
        segment = queue.register_file(args.video, args.camera, args.modality, args.start)
        print(f"已登记录像 {segment.id}，使用 worker 处理。")
    elif args.command == "worker":
        from uuid import uuid4
        from .index_job import run_worker

        return int(bool(run_worker(queue, STATE, args, uuid4().hex, drain=args.drain)))
    elif args.command == "reindex":
        from .reindex import reindex_missing

        from uuid import uuid4
        attempt = uuid4().hex
        with queue.worker_attempt(attempt):
            encoder = load_encoder(args)
            if args.expected_sha and encoder.metadata["model_sha256"] != args.expected_sha:
                raise ValueError("设备实际加载的模型版本已变化。请刷新并重新选择设备。")
            queue.worker_ready(attempt)
            count = reindex_missing(queue, STATE, encoder, worker_owned=True)
        print(f"本次完成 {count} 段。同一模型产物已存在的索引自动跳过。", flush=True)
    else:
        from .collection import collect
        from .worker_process import WORKER_OPTIONS

        config = camera_connection(args)
        seconds = 600 if args.trial else args.seconds
        mode = "trial" if args.trial else ("timed" if seconds is not None else "continuous")
        length = f"录制 {seconds} 秒" if seconds is not None else "持续采集到手动停止"
        print(f"机位 {args.camera}，{length}，数据目录 {queue.root}", flush=True)
        collect(queue, STATE, config, args.camera, args.modality, seconds=seconds, mode=mode,
                segment_seconds=args.segment_seconds, min_free_bytes=args.min_free_gib * 1024**3,
                auto_index=args.command == "live",
                worker_options={key: getattr(args, key, None) for key in WORKER_OPTIONS})
    return 0


if __name__ == "__main__":
    try:
        args = arguments()
        if args.command in {"record", "live", "worker"}:
            from webapp.paths import STATE
            from .retention import retention_service
            with retention_service(STATE):
                sys.exit(run(args))
        sys.exit(run(args))
    except KeyboardInterrupt:
        sys.exit("已停止。完成的录像会保留，下次运行 worker 可继续建库。")
    except Exception as error:
        sys.exit(getattr(error, "detail", None) or str(error) or type(error).__name__)
