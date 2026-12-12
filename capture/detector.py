"""Run SSDLite on its fixed input, returning person boxes in original frame pixels."""

import sys

import torch
from torch.nn.functional import interpolate
from torchvision.models.detection import SSDLite320_MobileNet_V3_Large_Weights, ssdlite320_mobilenet_v3_large
from torchvision.models.detection.transform import resize_boxes
from torchvision.ops import nms

from metaeye.inference_memory import is_cuda_oom, release_cuda_cache
from .detection_options import DEFAULT_MIN_HEIGHT_RATIO, DEFAULT_MIN_WIDTH_RATIO


def _cuda_fallback_reason(error):
    if is_cuda_oom(error):
        return "CUDA 显存不足"
    # Only inspect the actual error. PyTorch may append a list of registered
    # backends (including CUDA) to unrelated dispatcher errors.
    message = str(error).lower().strip().partition("\n")[0]
    if ("torchvision::nms" in message and
            ("with arguments from the 'cuda' backend" in message
             or "not implemented for 'cuda'" in message)):
        return "当前 torchvision 缺少行人检测所需的 CUDA NMS 算子"
    if ("no kernel image is available for execution on the device" in message
            or "cudaerrornokernelimagefordevice" in message):
        return "已安装的 CUDA 算子不支持当前显卡架构"
    return ""


class PedestrianDetector:
    def __init__(self, device, confidence, *, min_width_ratio=DEFAULT_MIN_WIDTH_RATIO,
                 min_height_ratio=DEFAULT_MIN_HEIGHT_RATIO):
        if not 0 <= min_width_ratio <= 1 or not 0 <= min_height_ratio <= 1:
            raise ValueError("行人框最小宽高占比须在 0 到 1 之间。")
        self.min_width_ratio = min_width_ratio
        self.min_height_ratio = min_height_ratio
        self.weights = SSDLite320_MobileNet_V3_Large_Weights.DEFAULT
        self.model = self._load_model()
        self.input_width, self.input_height = self.model.transform.fixed_size
        self.prepare = self.weights.transforms()
        self.person = self.weights.meta["categories"].index("person")
        self.confidence = confidence
        if device == "auto":
            device = "cuda" if torch.cuda.is_available() else "cpu"
        self.device = str(device)
        self.fallback_reason = ""
        self.on_device_change = None
        try:
            self.model.to(self.device)
            if torch.device(self.device).type == "cuda":
                self._probe()
        except RuntimeError as error:
            reason = _cuda_fallback_reason(error)
            if torch.device(self.device).type != "cuda" or not reason:
                raise
        else:
            return
        # Outside the handler so its traceback cannot retain partially moved CUDA tensors.
        self._switch_to_cpu(f"检测模型启动时{reason}，已切换到 CPU。")
        self._probe()

    @torch.inference_mode()
    def _probe(self):
        # A blank image may produce no candidates and skip NMS in torchvision.
        # Exercise the operator with one box as well as the full detector path.
        box = torch.tensor([[0., 0., 1., 1.]], device=self.device)
        nms(box, box[:, 2], 0.5)
        pixels = torch.zeros((3, self.input_height, self.input_width))
        self._detect(pixels, (self.input_width, self.input_height))

    def _load_model(self):
        return ssdlite320_mobilenet_v3_large(weights=self.weights).eval()

    def _switch_to_cpu(self, reason):
        self.model = None
        release_cuda_cache()
        self.model = self._load_model()
        self.device = "cpu"
        self.fallback_reason = reason
        print(reason, file=sys.stderr, flush=True)
        if self.on_device_change is not None:
            self.on_device_change()

    def _detect(self, pixels, original_size):
        output = self.model([pixels.to(self.device)])[0]
        keep = (output["labels"] == self.person) & (output["scores"] >= self.confidence)
        width, height = original_size
        # Compare before rounding to source pixels so the same relative box
        # passes on both the main stream and a lower-resolution substream.
        boxes = output["boxes"]
        keep &= (boxes[:, 2] - boxes[:, 0]) >= self.min_width_ratio * self.input_width
        keep &= (boxes[:, 3] - boxes[:, 1]) >= self.min_height_ratio * self.input_height
        boxes = resize_boxes(boxes[keep].cpu(), (self.input_height, self.input_width), (height, width))
        scores = output["scores"][keep].cpu().tolist()
        detections = []
        for (x1, y1, x2, y2), score in zip(boxes.tolist(), scores):
            box = (max(0, int(x1)), max(0, int(y1)), min(width, int(x2)), min(height, int(y2)))
            if box[2] > box[0] and box[3] > box[1]:
                detections.append((box, score))
        return detections

    @torch.inference_mode()
    def __call__(self, image):
        # The weights preset converts RGB to floats in [0,1]. SSDLite uses a fixed
        # bilinear resize, without antialiasing or letterboxing. Its channel-wise
        # affine normalization commutes with this resize and stays inside the model.
        pixels = interpolate(self.prepare(image).unsqueeze(0), size=(self.input_height, self.input_width),
                             mode="bilinear", align_corners=False).squeeze(0)
        try:
            return self._detect(pixels, image.size)
        except RuntimeError as error:
            reason = _cuda_fallback_reason(error)
            if torch.device(self.device).type != "cuda" or not reason:
                raise
        # Return a complete frame at once. The tracker sees no partial GPU detections.
        self._switch_to_cpu(f"行人检测时{reason}，已切换到 CPU 重算当前帧。")
        return self._detect(pixels, image.size)
