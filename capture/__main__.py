"""Local operator entry point: python -m capture --help."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from getpass import getpass
import json
import os
from pathlib import Path
import sys
from threading import Event

from .queue import SegmentQueue, capture_metadata


def arguments():
    parser = argparse.ArgumentParser(description="MetaEye 单摄像头录像与自动建库")
    commands = parser.add_subparsers(dest="command", required=True)
    live = commands.add_parser("live", help="持续录制并自动建库，默认采集十分钟")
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
        command.add_argument("--channel", type=int, choices=[101, 102], default=101)
        command.add_argument("--username", default="admin")
        command.add_argument("--seconds", type=int, default=600, help="采集总秒数")
        command.add_argument("--segment-seconds", type=int, default=10)
        command.add_argument("--min-free-gib", type=int, default=2)
    for command in (live, worker, reindex):
        command.add_argument("--model", help="工作台登记的 ReID 模型 ID；仅有一个时自动选择")
        command.add_argument("--reid-device", choices=["auto", "cpu", "gpu"],
                             help="行人比对设备；默认使用工作台偏好（初始为 auto）")
    for command in (live, worker):
        command.add_argument("--fps", type=float, default=5.0)
        command.add_argument("--confidence", type=float, default=0.50)
        command.add_argument("--device", choices=["cpu", "cuda"], help="行人检测设备，默认自动选择")
    worker.add_argument("--drain", action="store_true", help="处理完当前积压后退出")
    add.add_argument("video", type=Path)
    add.add_argument("--start", type=datetime.fromisoformat, required=True, help="第一帧的带时区时间")
    return parser.parse_args()


def load_encoder(args):
    from webapp.model_registry import models
    from webapp.paths import STATE
    from webapp.reid_preferences import read_preference
    from webapp.reid_runtime import load_reid

    available = [entry for entry in models() if entry["trajectory_ready"]]
    if args.model:
        available = [entry for entry in available if entry["id"] == args.model]
    if len(available) != 1:
        choices = ", ".join(entry["id"] for entry in available)
        raise ValueError(f"请用 --model 选择已登记的模型：{choices}" if choices else
                         "没有匹配且就绪的 ReID 模型，请检查模型登记和权重文件。")
    chosen = available[0]
    encoder = load_reid(chosen, getattr(args, "reid_device", None) or read_preference(STATE), STATE / "features")
    info = encoder.info
    print(f"ReID 模型 {chosen['id']}，{info['backend']} / {info['device_name']}，"
          f"SHA-256 {info['model_sha256']}。{info.get('reason', '')}", flush=True)
    return encoder


def load_indexer(args):
    encoder = load_encoder(args)
    from .indexer import VideoIndexer
    import torch

    device = args.device or ("cuda" if torch.cuda.is_available() else "cpu")
    torch.set_num_threads(4)
    print(f"行人检测设备 {device}", flush=True)
    return VideoIndexer(encoder=encoder, device=device, fps=args.fps, confidence=args.confidence)


def camera_connection(args):
    from pydantic import ValidationError
    from webapp.network_camera import CameraInput

    capture_metadata(args.camera, args.modality, datetime.now(timezone.utc))
    if min(args.seconds, args.segment_seconds) < 1 or args.min_free_gib < 0:
        raise ValueError("时长须为正数，最低剩余空间须为非负数。")
    password = getpass("摄像机密码（仅本次连接使用）：")
    try:
        config = CameraInput(address=args.address, port=args.port, channel=args.channel,
                             username=args.username, password=password)
    except ValidationError:
        raise ValueError("摄像机地址、端口、用户名或密码格式无效。") from None
    config.rtsp_url()
    return config


def run(args):
    if os.getenv("METAEYE_TEAM_MODE") == "1" or os.getenv("METAEYE_PUBLIC_HOST", "").strip():
        raise ValueError("采集命令面向本机工作台，请在本地模式使用。")
    from webapp.paths import STATE

    queue = SegmentQueue(STATE / "capture")
    if args.command == "status":
        print(json.dumps(queue.status(), indent=2, ensure_ascii=False))
    elif args.command == "retry":
        print(f"已重新排队 {queue.retry_failed()} 段。")
    elif args.command == "add":
        segment = queue.register_file(args.video, args.camera, args.modality, args.start)
        print(f"已登记录像 {segment.id}，使用 worker 处理。")
    elif args.command == "worker":
        from .worker import consume

        return int(bool(consume(queue, STATE, load_indexer(args), drain=args.drain)))
    elif args.command == "reindex":
        from .reindex import reindex_missing

        count = reindex_missing(queue, STATE, load_encoder(args))
        print(f"本次完成 {count} 段。同一模型产物已存在的索引自动跳过。", flush=True)
    else:
        from .recorder import record_camera

        indexer = load_indexer(args) if args.command == "live" else None
        config = camera_connection(args)
        stop = Event()
        options = dict(segment_seconds=args.segment_seconds, min_free_bytes=args.min_free_gib * 1024**3,
                       duration_seconds=args.seconds, stop=stop)
        print(f"机位 {args.camera}，目标时长 {args.seconds} 秒，数据目录 {queue.root}", flush=True)
        if args.command == "record":
            record_camera(config, queue, args.camera, args.modality, **options)
        else:
            from .worker import consume

            done = Event()
            with ThreadPoolExecutor(max_workers=1) as pool:
                recording = pool.submit(record_camera, config, queue, args.camera, args.modality, **options)
                recording.add_done_callback(lambda _: done.set())
                try:
                    failures = consume(queue, STATE, indexer, producer_done=done)
                finally:
                    stop.set()
                recording.result()
            return int(bool(failures))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(run(arguments()))
    except KeyboardInterrupt:
        sys.exit("已停止。完成的录像会保留，下次运行 worker 可继续建库。")
    except Exception as error:
        sys.exit(getattr(error, "detail", None) or str(error) or type(error).__name__)
