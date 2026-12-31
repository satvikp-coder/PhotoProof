# ADR-071: Dense Block-Matching Copy-Move Detection

## Status

Proposed / Needs Design

## Context

Issue #71: Evaluate dense block-matching copy-move detection for low-texture regions.

Keypoint-based methods (SIFT, #20-#24) miss copy-moves in flat regions (sky, walls,
smooth gradients) because there are no stable keypoints to match. Dense block-matching
divides the image into overlapping blocks and compares every block against every other
block using a similarity metric (ZNCC, SAD, or Zernike moments), detecting copy-moves
even in low-texture areas.

## Problem

- Keypoint detectors fail on flat/low-texture regions
- Copy-move in smooth areas goes undetected
- Need to quantify false positive rate from repetitive structures (similar-but-genuine
  objects, as in COVERAGE dataset)

## Proposed Approach

### Algorithm

1. **Block extraction**: Divide the working image into overlapping N×N blocks (e.g. 8×8,
   16×16) with stride S (e.g. 4, 8 pixels).

2. **Feature computation**: For each block, compute a rotation-invariant descriptor:
   - ZNCC (Zero-Normalized Cross-Correlation) between block pairs
   - Optionally Zernike moments for rotation invariance
   - Exclude blocks with low variance (flat blocks) as they are uninformative

3. **Pairwise comparison**: Compare each block against all other blocks within a search
   radius R (to limit O(N²) complexity). Use a similarity threshold T.

4. **Candidate clustering**: Group matching block pairs into candidate copy-move regions
   using displacement vector clustering (as in #22).

5. **Verification**: Apply RANSAC affine estimation (#23) to verify geometric
   consistency of clustered candidates.

6. **Mask generation**: Produce pixel-level source and target masks (#24).

### Complexity Management

- Full pairwise comparison is O((W·S)² · B²) where B is block size. Use:
  - Search radius limit (only compare blocks within R pixels)
  - Block variance pre-filtering (skip flat blocks)
  - Early termination on similarity threshold

### Integration with Fusion

Dense block-matching results feed into `fusion.rules` (#33) as an additional evidence
layer, weighted according to its reliability. It is complementary to keypoint-based
detection, not a replacement.

### Evaluation

- Test on synthetic copy_move samples (SyntheticDatasetGenerator, #72)
- Test on CoMoFoD and COVERAGE datasets (#64, #65) when available
- Report per-texture breakdown: flat, textured, structured regions
- Report false positive rate on repetitive structures (COVERAGE)

## Files

- `docs/plugins/index.md` - document dense block-matching as an additional detector
- `src/photoproof/plugins/copymove/dense_matching/` - new plugin package (future PR)

## Dependencies

- #72 (synthetic forgery generators) - CLOSED
- #20-#24 (copy-move chain) - #20, #21, #22, #23 CLOSED; #24 CLOSED
- #33 (evidence fusion) - CLOSED
- #64, #65 (dataset loaders) - CLOSED

## Decision

Defer implementation to a future PR. This ADR documents the design so implementation
can proceed when resources are available.
