# ADR-070: Optional TruFor Pretrained Model Integration

## Status

Proposed / Needs Design

## Context

Issue #70: Integrate optional TruFor pretrained model and compare with classical detectors.

TruFor (Liu et al.) is a deep learning-based image forgery detection model that
predicts manipulation probability maps. It offers a different detection paradigm
from classical detectors (ELA, DCT, noise, copy-move): end-to-end learned features
vs. hand-crafted statistical signals.

## Problem

- Classical detectors have known failure modes (JPEG grid destroyed by resizing,
  noise estimation fails on smooth regions, copy-move needs textured regions)
- A learned model may detect forgeries that classical methods miss
- Need to compare TruFor's output against classical fusion results
- Must not present TruFor scores as calibrated probabilities (#37 constraint)

## Proposed Approach

### Model Integration

1. **Optional dependency**: TruFor requires PyTorch and pretrained weights. It is an
   optional plugin - PhotoProof works without it.

2. **Plugin wrapper**: `plugins/detection/trufor/` - loads the model once, runs
   inference on the working image, outputs a manipulation probability map.

3. **Interface**: Follows the standard plugin contract (inputs: image.decoded,
   outputs: anomaly map + confidence). No filesystem access through plugin context.

4. **Fallback**: If PyTorch or weights are unavailable, the plugin reports
   NOT_APPLICABLE, never crashes.

### Comparison with Classical Detectors

- Run TruFor alongside classical detectors on the same image
- Compare per-pixel anomaly maps: where do they agree? where do they diverge?
- Fusion layer (#33) can include TruFor as an additional evidence layer
- Report divergence as a finding (not as definitive manipulation)

### Constraints

- **Never present scores as calibrated probabilities** (#37). TruFor outputs are
  heuristic scores, not probabilities.
- **Never report "authentic" verdict** (#108, #34). TruFor results are evidence,
  not proof.
- **No automatic model download** - weights must be manually obtained (#80 security).
- **Model runs in-process** until isolated worker (#9) exists - document this
  limitation.

### Evaluation

- Compare on synthetic forgeries (#72) - known ground truth
- Compare on CoMoFoD/CASIA v2 (#64, #65) - real-world forgeries when available
- Report: TPR, FPR, IoU, F1 per detector and for fusion with/without TruFor

## Files

- `docs/plugins/index.md` - document TruFor as an optional detector
- `src/photoproof/plugins/detection/trufor/` - new plugin package (future PR)

## Dependencies

- #33 (evidence fusion) - CLOSED
- #37 (calibration) - CLOSED (but TruFor scores remain uncalibrated)
- #72 (synthetic generators) - CLOSED
- #64, #65 (dataset loaders) - CLOSED
- #9 (isolated decoder) - OPEN (TruFor runs in-process until then)

## Decision

Defer implementation to a future PR. This ADR documents the design, constraints,
and evaluation plan.
