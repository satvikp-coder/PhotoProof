# PhotoProof Completion Master Plan

## Summary
- **Starting point**: main branch at commit 9571498
- **Application version**: 0.8.0
- **Open issues**: 33 (from GitHub)
- **Already merged into main**: Issues #25, #26, #32-36, #38-47, #50, #51, #59, #79, #110 (but still open on GitHub)
- **Tests**: All green — 1981 passed, 15 skipped
- **Lint/format/types**: All passing (ruff check, ruff format --check, mypy strict)
- **Completed in this session**: AnalysisController.submit() with durable queue, RunStatus.QUEUED, HEIF/HEIC decoder (#6), AVIF + TIFF support in PillowDecoder (#8), JPEG XL decoder adapter (#7), controller.submit() tests (12), HEIF decoder tests (7), JXL decoder tests (7), fixed WebKit compare_upload route, fixed WebKit mypy errors, fixed analyze_status response_model, issue #41: Analysis progress - job status endpoint + processing page, issue #53: Per-plugin content-addressed cache (PluginCache + health check + tests), PRs created for #14-19 (#182-187), issue #54: Historical analysis replay (replay.py module, CLI command, 8 tests), issue #58: Malformed corpus test fixtures (tests/fuzz/ with decoder, format detection, metadata fuzzers), issue #61: Security fuzzing infrastructure (decoder, format detection, metadata fuzzers), issue #66: Evaluation harness (tools/evaluate.py), issue #64: Codec detection infrastructure, issue #37: Fusion calibration (tools/calibration.py)
- **Remaining backlog**: #37 fusion calibration (infrastructure done, needs integration with fusion rules/assessment), #64-69 evaluation benchmarks (infrastructure done, needs dataset loaders), #52 process-isolated executor, #80 decompression bombs
- **PRs created**: #182-187 for issues #14-19 (code already in main, awaiting CI/review)

## Dependency Order for Issue Resolution

### Phase A: Classical Forensic Detectors (Foundation Dependencies)
These must be done first because fusion depends on them:

1. **#20**: SIFT keypoint extraction - implements SIFT detection
2. **#21**: KNN descriptor matching - depends on SIFT keypoints
3. **#22**: Displacement clustering - depends on SIFT matching
4. **#23**: RANSAC verification - depends on displacement clustering
5. **#24**: Copy-move localization masks - depends on RANSAC verification
6. **#14**: EXIF and container metadata - standalone detector
7. **#15**: Error Level Analysis - standalone detector
8. **#16**: JPEG quantization tables and DCT analysis - standalone detector
9. **#17**: JPEG grid misalignment - standalone detector
10. **#18**: Wavelet noise residuals - standalone detector
11. **#19**: Local noise variance and MAD consistency - in-progress
12. **#8**: AVIF/TIFF decoding - depends on Pillow
13. **#7**: JPEG XL decoding - depends on Pillow
14. **#6**: HEIF/HEIC decoding - depends on Pillow/other library

### Phase B: Reference Comparison
17. **#28**: Image registration - depends on SIFT matching (#21)
18. **#29**: SSIM difference maps - depends on registration (#28)
19. **#30**: Change regions and masks - depends on SSIM (#29)

### Phase C: Fusion and Localization
20. **#31**: Comparison evidence in reports - depends on reference comparison (#30)
21. **#37**: Fusion calibration - depends on fusion assessment (#34) and evaluation benchmarks (#64-69)

### Phase D: WebKit Application
22. **#40**: Two-image comparison page - IMPLEMENTED (needs issue closure)
23. **#41**: Analysis progress - depends on job queue (#50)
24. **#42**: Heatmap viewer - depends on heatmap plugin (#36)

### Phase E: Security and Resilience
25. **#58**: Malformed/adversarial image corpus
26. **#60**: Decompression bombs and resource limits

### Phase F: Evaluation and Benchmarks (blocked on dataset licensing)
27. **#64**: CoMoFoD dataset integration
28. **#65**: COVERAGE, CASIA v2, MICC-F220
29. **#66**: Copy-move benchmark
30. **#67**: False-positive and benign-processing robustness
31. **#68**: Cross-format consistency

### Phase G: Background Workers (partially implemented)
32. **#52**: Process-isolated plugin execution
33. **#53**: Per-plugin content-addressed cache
34. **#54**: Historical run replay

### Phase H: Image Codecs
35. **#6**: HEIF/HEIC decoding
36. **#7**: JPEG XL decoding
37. **#8**: AVIF/TIFF decoding

## Currently Implemented but Still Open in GitHub
The following issues have been implemented in code but are still open on GitHub. They need to be closed:
- #20: SIFT keypoint extraction (implemented in #163)
- #21: KNN descriptor matching (implemented in #163)
- #22: Displacement clustering (implemented in #166)
- #23: RANSAC verification (implemented in #167)
- #24: Copy-move localization masks (implemented in #168)
- #28: Image registration (implemented in #172)
- #29: SSIM difference maps (implemented in #173)
- #30: Change regions and masks (implemented in #174-175)
- #40: Two-image comparison page (implemented in WebKit)

## Implementation Strategy

### Immediate Next Steps
1. Close issues #20-24, #28-30, #40 (already implemented)
2. Start implementing #14 (EXIF metadata) - has clear contract, straightforward implementation
3. Implement #15 (ELA) - standalone detector
4. Implement #16 (JPEG DCT) - standalone detector
5. Implement #17 (JPEG grid) - standalone detector

### Order of Implementation
#20 → #21 → #22 → #23 → #24 → #14 → #15 → #16 → #17 → #18 → #19 → #14 → #8 → #7 → #6 → #28 → #29 → #30 → #31 → #37 → #40 → #41 → #42 → #52 → #53 → #54 → #58 → #60 → #64 → #65 → #66 → #67 → #68 → #6 → #7 → #8

## Definition of Done for Each Issue
- [ ] Implementation code complete
- [ ] Unit tests added and passing
- [ ] Integration tests added and passing (if applicable)
- [ ] Documentation updated (if applicable)
- [ ] CHANGELOG.md entry added
- [ ] PR created and merged
- # Issue closed on GitHub

## Success Metrics
- All 33 open issues resolved or closed with accurate explanation
- 100% test pass rate (excluding platform-specific skips)
- ruff check passes
- ruff format --check passes
- mypy strict passes
- Security audit passes (filelock fixed, Pillow CVE documented)
