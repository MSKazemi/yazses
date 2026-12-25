# Research: Android model download and air-gap — platform constraints and provenance checks

**Issue:** [#809](https://github.com/MSKazemi/yazses/issues/809), parent [#789](https://github.com/MSKazemi/yazses/issues/789). Feeds [#90](https://github.com/MSKazemi/yazses/issues/90), epic [#81](https://github.com/MSKazemi/yazses/issues/81).
**Snapshot:** `main` at `ad0420a7`, web sources read 2026-12-25.
**Status:** research only. No decision, no ADR edit, no code change, no build, test, emulator or device run. No model was downloaded.

This is a delta on the [first-use journey note](2026-11-06-android-first-use-journey-and-model-provisioning-ux.md), which holds the journey (J4-J7), the failure-state table, the provenance threat table (section 4) and the synthetic script (section 5). That note cited no Android documentation of its own for downloading or storage. This one does, and checks the catalogue against upstream. Nothing above is repeated.

Labels: **[Doc]** read on the linked official page. **[Observed]** an HTTP response or metadata file seen on 2026-12-25. **[Code]** read in this checkout. **[Inference]** mine. **[Unverified]** needs a device or a source.

## 1. The two catalogue entries match upstream metadata

[Observed] The Git LFS pointer files at the pinned revision `5359861c739e955e79d9a303bcbc70fb988958b1` (the `/raw/` URL, about 130 bytes each) give:

| Entry | Pointer `oid sha256` | Pointer `size` | `models.json` |
|---|---|---|---|
| `ggml-tiny.en.bin` | `921e4cf8…920b1f` | 77704715 | equal |
| `ggml-base.en.bin` | `a03779c8…c6d002` | 147964211 | equal |

This shows that the catalogue agrees with what the host declares. It does not re-hash the weights.

[Observed] The [model repository](https://huggingface.co/ggerganov/whisper.cpp) metadata declares `license: mit`. At the pinned revision the only non-`ggml-` files are `.gitattributes` and `README.md`, so **there is no licence text to link to there**. [Inference] A licence screen has to carry the MIT text in the APK; OpenAI's [LICENSE](https://github.com/openai/whisper/blob/main/LICENSE) is MIT, "Copyright (c) 2022 OpenAI". Which copyright lines the converted files need is a maintainer licensing call.

## 2. What the download actually talks to

[Observed] A `HEAD` on the catalogue URL returns `302` to **a different host**, `us.aws.cdn.hf.co`, then `200` with `Accept-Ranges: bytes`. Consequences for #90:

- The consent screen and privacy text should name the publisher and its delivery network, not only `huggingface.co`. The CDN host name can differ by region and over time [Inference], so do not pin it or print it as fixed.
- `ModelCatalogue.urlProblem` checks the catalogue URL only. The client must require HTTPS on every redirect hop. The in-APK SHA-256 is what protects the bytes, whichever host serves them.
- [Inference] Resume from the catalogue URL each time and do not store the redirected URL, which carries a query string and may expire.
- The first response carries `X-Linked-Etag` equal to the SHA-256; the final response's `ETag` is a different value. A resume validator must not compare the final `ETag` with the catalogue digest.
- [Observed] The response also carried an unauthenticated-request warning and a rate limit (3000 resolver requests per 300 s). [Inference] A shared NAT could hit it, so HTTP 429 needs its own message and no retry loop.
- [Inference] The client should stop at `sizeBytes`. A server that sends more must not fill the disk before the hash rejects it.

## 3. Choosing the download mechanism

ADR-MOB-006 section 3 says "a WorkManager job". Current documentation narrows how:

- [Doc] [User-initiated data transfer jobs](https://developer.android.com/develop/background-work/background-tasks/uidt) (page updated 2026-12-23) exist from API 34, need `RUN_USER_INITIATED_JOBS`, a `JobService` and a notification, must be scheduled while the app is visible, and are not subject to standby-bucket quotas. There is no Jetpack wrapper; the page's fallback below API 34 is a WorkManager foreground worker.
- [Doc] The [transfer options page](https://developer.android.com/develop/background-work/background-tasks/data-transfer-options) puts plain WorkManager at tasks under 10 minutes and names "downloading a file" for a user-initiated job. [Inference] 148 MB exceeds 10 minutes below about 2 Mbit/s.
- [Doc] [Long-running workers](https://developer.android.com/develop/background-work/background-tasks/persistent/how-to/long-running): apps targeting API 34+ must declare a foreground service type; on Android 16 such workers can exhaust the job quota, and the page suggests a user-initiated job.
- [Doc] [Foreground service timeouts](https://developer.android.com/develop/background-work/services/fgs/timeout): apps targeting Android 15+ get 6 hours of `dataSync` per 24 hours.
- [Doc] In the Task Manager, a user's Stop on a user-initiated job kills the whole process without `onStopJob()`. [Inference] In an IME app that takes the keyboard process with it unless the download runs in a separate process. Resume state has to be what is on disk, which `ResumePlan` already assumes.

[Inference] Candidate: user-initiated job on API 34+, WorkManager foreground worker on 26-33, one pure decision shared by both. This adds `FOREGROUND_SERVICE`, `FOREGROUND_SERVICE_DATA_SYNC`, `RUN_USER_INITIATED_JOBS` and `POST_NOTIFICATIONS` to the discussion of the permission golden file and ADR-MOB-007's table. It is a **proposed** clarification of MOB-006 section 3 for the #98 review batch, not a change made here. [Unverified] the exact permission set, and notification behaviour when the user denied notifications.

## 4. Storage, backup, sideload, offline

**Free space.** [Doc] [`StorageManager.getAllocatableBytes`](https://developer.android.com/reference/android/os/storage/StorageManager) (API 26, equal to `minSdk`) returns what the app can allocate, typically more than `File.getUsableSpace()`, and `allocateBytes` can reserve it. [Inference] Ask for `sizeBytes` minus the partial length, before the tap completes; a sideload needs a full second copy.

**Where weights live.** [Doc] [Auto Backup](https://developer.android.com/identity/data/autobackup) includes `getFilesDir()` by default and always excludes `getNoBackupFilesDir()`. It also says `allowBackup="false"` does not stop device-to-device transfer on some manufacturers' devices for apps targeting API 31+. ADR-MOB-006 section 5 allows `filesDir/noBackupFilesDir`; only the second is excluded without rules. [Inference] #90 should name `noBackupFilesDir` for models, partials and the unverified marker together, so a restore cannot separate a file from its marker.

**`adb push`.** ADR-MOB-006 section 4 offers "SAF or `adb push`" into app-private storage. [Doc] [App-specific storage](https://developer.android.com/training/data-storage/app-specific): the system prevents other apps from reading the internal directories. [Inference] For a release build, `adb push` can only place the file in shared storage, after which the user still imports it through the picker; the documented command should say so. [Unverified] on a device.

**Picker.** [Doc] [Documents and files](https://developer.android.com/training/data-storage/shared/documents-files): on Android 11+ single files under `Android/data/` and `Android/obb/` cannot be picked. A URI grant lasts until restart unless persisted; [Inference] an import that copies needs no persisted grant. A chosen document can be virtual or cloud-backed, so "import from a file" can use the network through another app: the offline text should not claim otherwise.

**Turning the network off.** [Doc] [`INTERNET`](https://developer.android.com/develop/connectivity/network-ops/connecting) is a normal permission, granted at install. So there is no runtime permission the user can revoke. [Unverified] whether any given device offers a per-app block. The sentence in ADR-MOB-006 section 2 ("you can disable network access for this app entirely") promises a control this note could not find; airplane mode, which is global, is the portable instruction.

**Cleartext.** [Doc] [Network security configuration](https://developer.android.com/privacy-and-security/security-config): disabled by default when targeting API 28+, but on by default up to Android 8.1 when targeting API 27 or lower. With `targetSdk` 34 the default is off on every level [Inference from that page's targeting rule]; MOB-006 still asks for it to be explicit, and no manifest sets it yet.

## 5. Provenance points not in the earlier threat table

| Point | State |
|---|---|
| An unverified sideload is handed to a native model parser | [Inference] The label informs, it does not contain. #90/#87 should treat a parse failure as a user error and record that a hostile file is out of what the checksum covers |
| `UnverifiedSideload` carries only a digest (`InstallPlan.kt:40`) | [Code] no file name, engine or id rule exists for storing it. Needs one that cannot collide with a catalogue id or `.part` |
| The mismatch block is keyed by id (`DownloadPolicy.kt:82`) | [Code] see below |

**Latent defect for #90 (not fixed here).** `previousMismatchFor` is a `Set<String>` of ids. If a release ships a wrong digest for `base.en`, the user records a mismatch, and the next release corrects the digest under the same id, `decide` still returns `PREVIOUS_MISMATCH`. `InstallPlan.tempNameFor` already keys on id plus digest; the block should too. No caller exists today.

## 6. Added cases for the synthetic script

Extend section 5 of the earlier note; all are emulator or device work, none was run.

| # | Inject | Pass signal |
|---|---|---|
| S11 | Redirect to `http://`; HTTP 429; body longer than `sizeBytes` | Refused or stopped with a distinct message; no retry loop |
| S12 | Free space below `sizeBytes`, on download and on import | Refused before writing |
| S13 | Task Manager Stop at 50 % on API 34+; reopen | Offers resume from disk; keyboard comes back |
| S14 | Notifications denied, then download | Progress and cancel still reachable in the app |
| S15 | Backup and device transfer, then restore | No model, partial or marker is restored |

CI can cover the pure halves (redirect rule, space decision, mismatch key). S13-S15 are verified-on-device only. Battery, thermal and accessibility behaviour during a download were not measured.

## 7. Recommendation

For #90, in order: key the mismatch block on id plus digest; store under `noBackupFilesDir`; add redirect, size-cap, 429 and free-space rules as pure decisions; decide the API 34+ mechanism before writing the worker. For #91: ship the licence text, name the delivery network, and replace the per-app network promise with airplane mode. The last one and the mechanism choice are the two places where a **proposed** amendment to ADR-MOB-006 is worth raising in #98.
