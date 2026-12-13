"""Recognize GPU allocation failures without making torch a web-service dependency."""
import gc
import sys


def is_cuda_oom(error):
    message = str(error).lower()
    torch = sys.modules.get("torch")
    oom = getattr(getattr(torch, "cuda", None), "OutOfMemoryError", ())
    if isinstance(error, oom) and not any(tag in message for tag in ("cpuallocator", "defaultcpuallocator")):
        return True
    if any(tag in message for tag in ("cudaerrormemoryallocation", "cublas_status_alloc_failed",
                                      "cudnn_status_alloc_failed")):
        return True
    return "cuda" in message and ("out of memory" in message or "failed to allocate memory" in message)


def release_cuda_cache():
    """Call after dropping failed tensors and leaving the exception handler."""
    gc.collect()
    torch = sys.modules.get("torch")
    try:
        if torch is not None and torch.cuda.is_initialized():
            torch.cuda.empty_cache()
    except RuntimeError:
        # Releasing unused blocks is best effort. A damaged CUDA context must not block CPU recovery.
        pass
