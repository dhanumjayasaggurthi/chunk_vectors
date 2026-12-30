# GCP production quota reference

Recorded 2026-12-16 from operator-supplied Cloud Console screenshots. These are observed project ceilings, not reserved capacity, approved spend or measured throughput. The application's Vision OCR and Translation Basic v2 calls succeeded; quota inspection was denied. Reconfirm the consuming/billing project and shared allocation with the platform team before changing limits.

## Vision

| Quota | Project limit | Per-user limit |
|---|---:|---|
| API requests/min | 1,800 | Unlimited |
| Document text detection operations/min | 1,800 | Unlimited |
| Text detection operations/min | 1,800 | Unlimited |
| Async document pages in processing | 10,000 | Not shown |
| Async annotation images in processing | 8,000 | Not shown |
| Image properties, object localization, label, logo, landmark, crop hints, safe search, web and face detection (each feature/min) | 1,800 each | Unlimited |

## Translation

| Quota | Project limit | Per-user limit |
|---|---:|---|
| v2 requests/min | 300,000 | Unlimited |
| v3 requests/min | 6,000 | Unlimited |
| v2/v3 general model characters/min | 6,000,000 | 6,000,000 |
| v2/v3 general model characters/day | Unlimited | Not shown |
| v3 document pages/min | 2,400 | 2,400 |
| v3 batch document pages/min | Unlimited | Unlimited |
| v3 batch general model characters/day | Unlimited | Not shown |
| v3 batch AutoML characters/day | Unlimited | Not shown |
| Translation LLM requests/min | 900 | Not shown |
| AutoML characters/min | 100,000 | Unlimited |
| Supported languages list requests/min | 600 | Not shown |
| Romanization requests/min | 6,000 | Not shown |
| Romanization characters/min | 100,000 | Not shown |
| Transliteration-enabled requests/min | 6,000 | Not shown |
| Transliteration characters/min | 100,000 | Not shown |
| AutoML unique models/day | 30 | Not shown |
| Concurrent custom model training | 2 | Not shown |

## Capacity and operating rules

Theoretical ceilings: Vision 30 image operations/s, 108,000/h and 2,592,000 per 24h; translation 100,000 Unicode characters/s or 360 million/h. A 75% planning envelope would be 1,350 OCR images/min and 4.5M characters/min, conditional on exclusive approved capacity. These are not new runtime defaults. No active quota setting changes in this release.

Vision synchronous image annotation allows at most 16 images per request; count each image separately against the feature quota and count requests independently. Multiple regions/retries per PDF page consume additional quota. Async in-processing quotas are backlog/concurrency limits, not rates. Async PDF OCR requires approved storage and independent integration/evidence qualification; it is not enabled by these values.

Translation Basic v2 uses NMT; count Unicode code points including whitespace and enforce the serialized request byte limit (100 KB maximum for Basic). Smaller requests around 5,000 code points are recommended for latency. v2 and v3 synchronous general-model quotas share the character pool. At 300 requests/min and 5,000 characters/request, even fully occupied batches cap throughput at 1.5M characters/min. Unlimited daily quota is not unlimited budget.

Coordinate extraction.ocr_requests_rpm, extraction.ocr_images_ipm and deferred_ocr.rpm/ipm. Shared OCR quota is keyed by project within the database; independent databases and external clients do not share this limiter. Translation limits (DEPLOYMENT.translation_rpm and translation_characters_per_minute) are per coordinator, not globally shared. Allocate across all hosts rather than multiplying project caps by worker count. Azure quotas are separate. Never reset active quota state to bypass conflicts. Monitor retries, 429/403, effective throughput, memory, disk and actual consumed units; preserve fidelity under backpressure.

Provider references: https://cloud.google.com/vision/quotas and https://cloud.google.com/translate/quotas . Provider documentation establishes counting semantics, while the screenshots establish project values.
