"""Run SSDLite on its fixed input, returning person boxes in original frame pixels."""

import sys

import torch
from torch.nn.functional import interpolate
from torchvision.models.detection import SSDLite320_MobileNet_V3_Large_Weights, ssdlite320_mobilenet_v3_large
from torchvision.models.detection.transform import resize_boxes

from metaeye.inference_memory import is_cuda_oom, release_cuda_cache


class PedestrianDetector:
    def __init__(self, device, confidence):
        self.weights = SSDLite320_MobileNet_V3_Large_Weights.DEFAULT
        self.model = self._load_model()
        self.input_width, self.input_height = self.model.transform.fixed_size
        self.prepare = self.weights.transforms()
        self.person = self.weights.meta["categories"].index("person")
        self.confidence = confidence
        self.device = str(device)
        self.fallback_reason = ""
        self.on_device_change = None
        try:
            self.model.to(self.device)
        except RuntimeError as error:
            if torch.device(self.device).type != "cuda" or not is_cuda_oom(error):
                raise
        else:
            return
        # Outside the handler so its traceback cannot retain partially moved CUDA tensors.
        self._switch_to_cpu("检测模型加载时 CUDA 显存不足，已切换到 CPU。")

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
        boxes = resize_boxes(output["boxes"][keep].cpu(), (self.input_height, self.input_width), (height, width))
        scores = output["scores"][keep].cpu().tolist()
        detections = []
        for (x1, y1, x2, y2), score in zip(boxes.tolist(), scores):
            box = (max(0, int(x1)), max(0, int(y1)), min(width, int(x2)), min(height, int(y2)))
            if box[2] - box[0] >= 16 and box[3] - box[1] >= 28:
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
            if torch.device(self.device).type != "cuda" or not is_cuda_oom(error):
                raise
        # Return a complete frame at once. The tracker sees no partial GPU detections.
        self._switch_to_cpu("行人检测时 CUDA 显存不足，已切换到 CPU 重算当前帧。")
        return self._detect(pixels, image.size)
