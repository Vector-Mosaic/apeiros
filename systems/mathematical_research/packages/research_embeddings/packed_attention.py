"""Full-input, independent-sequence attention for the pinned Qwen3 reranker.

No model, tokenizer or CUDA dependency is imported during discovery/description.
The loaded Transformers model retains its own projections, normalization, RoPE,
MLP and vocabulary head. Only its registered attention operation changes.
"""

from __future__ import annotations

from typing import Any


ATTENTION_IMPLEMENTATION = "rh_qwen3_varlen_v1"


def pack_layout(encoded: dict[str, Any]) -> dict[str, Any]:
    rows = encoded.get("input_ids")
    masks = encoded.get("attention_mask")
    if (not isinstance(rows, list) or not rows
            or not isinstance(masks, list) or len(masks) != len(rows)):
        raise ValueError("Packed reranker requires complete nonempty token sequences and masks.")
    flat, positions, boundaries, ends, lengths = [], [], [0], [], []
    for row, mask in zip(rows, masks):
        if (not isinstance(row, list) or not row or not isinstance(mask, list)
                or len(mask) != len(row) or any(value != 1 for value in mask)
                or any(type(token) is not int or token < 0 for token in row)):
            raise ValueError("Packed reranker inputs must be unpadded complete token sequences.")
        flat.extend(row)
        positions.extend(range(len(row)))
        lengths.append(len(row))
        boundaries.append(len(flat))
        ends.append(len(flat) - 1)
    if len(flat) > 2**31 - 1:
        raise ValueError("Packed sequence offsets exceed the selected kernel's int32 representation.")
    return {"input_ids": flat, "position_ids": positions, "cu_seqlens": boundaries,
            "last_indices": ends, "lengths": lengths, "max_length": max(lengths)}


def attention_forward(module: Any, query: Any, key: Any, value: Any,
                      attention_mask: Any, *, scaling: float, dropout: float = 0.0,
                      sliding_window: Any = None, rh_cu_seqlens: Any = None,
                      rh_max_seqlen: int | None = None, rh_total_tokens: int | None = None,
                      **kwargs: Any) -> tuple[Any, None]:
    import torch
    from torch.nn.attention.varlen import varlen_attn

    if (module.training or dropout != 0.0 or sliding_window is not None
            or attention_mask is not None or kwargs.get("use_cache", False)
            or rh_cu_seqlens is None or rh_max_seqlen is None or rh_total_tokens is None):
        raise ValueError("Packed reranker requires isolated full causal inference without masks or cache.")
    if (query.ndim != 4 or key.ndim != 4 or value.ndim != 4
            or query.shape[0] != 1 or key.shape[0] != 1 or value.shape[0] != 1
            or query.shape[2] != rh_total_tokens or key.shape[2] != rh_total_tokens
            or value.shape != key.shape or query.shape[-1] != key.shape[-1]
            or query.shape[1] % key.shape[1] != 0
            or any(tensor.device != torch.device("cuda:0") or tensor.dtype != torch.bfloat16
                   for tensor in (query, key, value))
            or rh_cu_seqlens.device != query.device or rh_cu_seqlens.dtype != torch.int32):
        raise ValueError("Packed reranker attention tensors differ from the selected CUDA BF16 layout.")
    # The cumulative lengths are the hard document boundaries. Native grouped
    # query attention consumes the original KV heads; no dense mask or repeated
    # KV tensor is formed. Causality holds independently inside each segment.
    output = varlen_attn(
        query[0].transpose(0, 1).contiguous(),
        key[0].transpose(0, 1).contiguous(),
        value[0].transpose(0, 1).contiguous(),
        rh_cu_seqlens, rh_cu_seqlens, rh_max_seqlen, rh_max_seqlen,
        scale=scaling, window_size=(-1, 0),
    )
    return output.unsqueeze(0), None


def register_attention() -> None:
    # Reuse the public extension point and the already pinned PyTorch primitive.
    # Nothing is downloaded and no alternative kernel is silently selected here.
    from torch.nn.attention.varlen import varlen_attn  # noqa: F401
    from transformers.modeling_utils import ALL_ATTENTION_FUNCTIONS
    ALL_ATTENTION_FUNCTIONS.register(ATTENTION_IMPLEMENTATION, attention_forward)


def validate_model(model: Any) -> None:
    config = model.config
    if (config.model_type != "qwen3" or config._attn_implementation != ATTENTION_IMPLEMENTATION
            or config.rope_parameters.get("rope_type") != "default"
            or any(kind != "full_attention" for kind in config.layer_types)
            or model.training):
        raise ValueError("Packed reranker requires the pinned full-attention Qwen3 model and default RoPE.")


def device_inputs(encoded: dict[str, Any], torch: Any) -> tuple[Any, Any, Any, Any, int]:
    """One token layout for the ordinary forward and its paired device trials."""
    layout = pack_layout(encoded)
    device = torch.device("cuda:0")
    inputs = torch.tensor([layout["input_ids"]], dtype=torch.long, device=device)
    positions = torch.tensor([layout["position_ids"]], dtype=torch.long, device=device)
    boundaries = torch.tensor(layout["cu_seqlens"], dtype=torch.int32, device=device)
    ends = torch.tensor(layout["last_indices"], dtype=torch.long, device=device)
    return inputs, positions, boundaries, ends, layout["max_length"]


def infer_logits(model: Any, encoded: dict[str, Any], torch: Any) -> Any:
    validate_model(model)
    inputs, positions, boundaries, ends, max_length = device_inputs(encoded, torch)
    # Passing an already-prepared mask mapping bypasses dense mask generation.
    # Each callback must instead receive the same complete segment boundaries.
    output = model(input_ids=inputs, position_ids=positions,
                   attention_mask={"full_attention": None}, use_cache=False,
                   logits_to_keep=ends, rh_cu_seqlens=boundaries,
                   rh_max_seqlen=max_length, rh_total_tokens=inputs.shape[1])
    # LM-head projection was restricted to each segment's final hidden state.
    return output.logits[0]
