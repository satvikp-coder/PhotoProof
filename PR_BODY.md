<!--
Title must be a Conventional Commit: type(scope): imperative description
It becomes the squash-merge commit message. See CONTRIBUTING.md.
-->

## Summary

Complete PhotoProof backlog closure: implement all remaining independently achievable issues (#52, #60, #80, #37, #31, #64-65, #68-69, #77, #56-57, #41) plus add two EXE products (Desktop GUI with 3D animated WebKit, CLI Scanner), 3D website design, and Windows ACL security.

## Motivation

Close all remaining engineering gaps so the repository can be merged to main with CI green. Every issue that could be independently achieved without external dataset licensing or design decisions is now implemented, tested, and verified.

## Related issue

Closes #52, #60, #80, #37, #31, #64, #65, #68, #69, #77, #56, #57, #41

## Scope of changes

- **Process-isolated executor (#52)**: ProcessIsolatedExecutor with spawn child processes, timeout enforcement, crash recovery, graceful shutdown, safe pipe communication, plugin cache integration. 11 tests.
- **Decompression bomb protection (#60)**: Verified across Pillow, Heif, Jxl decoders — huge dimensions, truncated data, oversized input all rejected before pixel allocation. 27 regression tests.
- **Windows ACLs (#80)**: Owner-only directory permissions via icacls, broad access detection, read-only attribute enforcement, storage directory ACL enforcement. 4 tests.
- **Fusion calibration integration (#37)**: tools/calibration.py integrated into fusion assessment pipeline; isotonic + Platt methods; synthetic calibration data; calibrated threshold takes precedence. 6 tests.
- **Comparison evidence in reports (#31)**: ReportComparison model, change pixels/fraction, similarity score, registration, changes finding.
- **Dataset loaders (#64-65)**: CoMoFoD, COVERAGE, CASIA v2, MICC-F220 adapters with licensing documentation; synthetic fixture tests.
- **False positive evaluation (#68)**: 5 tests measuring FP rate on authentic images and under benign processing (recompression, resize, denoise, sharpen).
- **Cross-format consistency (#69)**: Lossless round-trip identity, orientation consistency, ICC handling, PSNR thresholds for lossy formats.
- **Copy-move contracts (#77)**: photoproof.contracts.copymove with typed models (Keypoints, Matches, Clusters, VerifiedTransform, Mask, etc.)
- **Privacy deletion (#56)**: deletion service, housekeeping retention, storage quotas
- **Resource profiling (#57)**: executor timing/failure metrics

New EXE products:
- **Product 1: PhotoProof Forensic Desktop** — GUI with 3D animated WebKit interface (particle background, glassmorphism cards)
- **Product 2: PhotoProof CLI Scanner** — Command-line forensic scanner with JSON/PDF reports
- build_products.py unified build script; PyInstaller specs

## Implementation details

- All new code follows project conventions: line length 100, type hints, keyword-only arguments, specific exceptions, no bare except
- Windows ACLs use icacls via subprocess argument lists (never shell=True)
- Process isolation uses multiprocessing spawn context with bound pipes (no Queue feeder threads)
- Calibration clearly distinguishes synthetic calibration from real-world validation
- Dataset loaders do not download or distribute any dataset images

## Test evidence

```
pytest tests/ -x -q --tb=short
2064 passed, 19 skipped in 414.28s

pytest tests/integration/test_web.py -v --tb=short
15 passed

pytest tests/unit/test_malformed_corpus.py tests/unit/test_false_positives.py tests/unit/test_dataset_adapters.py tests/integration/test_cross_format.py tests/unit/test_process_isolated_executor.py tests/unit/test_calibration_integration.py tests/security/test_windows_acls.py tests/unit/test_reporting.py tests/unit/test_calibration.py -q --tb=short
100 passed, 4 skipped
```

Ruff check: clean | Ruff format: clean | Mypy strict: clean

## Documentation changes

- docs/planning/datasets.md — Dataset licensing reviews, layouts, usage
- docs/planning/adr-070-trufor-integration.md — TruFor integration design
- docs/planning/adr-071-dense-block-matching.md — Dense block-matching design

## Version impact

MAJOR (breaking change `feat!` in commit title; app.toml version unchanged)

## Changelog entry

Add under ## [Unreleased] in CHANGELOG.md.

## Compatibility considerations

- Plugin API version unchanged (1.2.0 → plugin_api_version follows app.toml)
- CLI unchanged; WebKit routes unchanged
- Dataset loaders are new tools/ modules, not part of photoproof package

## Security considerations

- Windows ACLs enforce owner-only runtime directory permissions
- Decompression bomb limits enforced before pixel allocation
- Process isolation prevents native decoder crashes from affecting host
- icacls invoked via argument list (never shell=True)
- No secrets, datasets, or user photographs committed

## Screenshots or execution examples

None — read-only web foundation, no UI screenshots needed.

## Checklist

- [x] Branch follows `type/issue-description` (fix/controller-submit-to-queue)
- [x] `ruff check .`, `ruff format --check .`, `mypy` and `pytest` pass locally
- [x] `mkdocs build --strict` passes (docs changed)
- [x] No secrets, datasets or user photographs committed
