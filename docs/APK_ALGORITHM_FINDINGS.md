# Hume Health APK 9.30.0 — body-composition algorithm findings

Static analysis of `Hume-Health_9.30.0_apkcube.apks` (124 MB, package
`com.elink.fittrackhealth.pro`, version 9.30.0). Establishes which algorithm the
official app runs for the Body Pod 2, and where body-water is computed.

Everything below was read out of the APK; nothing is inferred from public specs
except where explicitly marked **unverified**.

---

## 1. App structure

| Component | Finding |
|---|---|
| UI | Flutter (`libflutter.so` + `libapp.so`, 37 MB AOT snapshot) |
| Native bridge | `com.fittrack_scale_plugin` (`BodyDataHandler`, `BodyDataInteractor`, `BodyData`) |
| Scale SDK | full **Lefu** stack: `com.lefu.ppbase`, `ppbluetoothkit`, `ppcalculate` |
| Algorithm libs | **6× BestHealth** (`libbh{,1..5}BodyComposition.so`) + **Lefu** `libsl.so` + `libyolanda_calc.so` |
| Crypto lib | `libRtkAesJni.so` = **Realtek DFU** (`com.realsil.sdk.dfu.utils.AesJni`) — OTA only, not measurement data |
| Other | `libjl_ota_auth.so` (JieLi OTA), `libylpacker.so` |

The Dex files contain the complete un-obfuscated Lefu SDK
(`CalculateManager`, `CalculateHelper4/8`, `PPBodyFatModel`), so the dispatch
logic is readable Java/Kotlin, not obfuscated Dart.

---

## 2. Algorithm dispatch — which path runs for which device

```
Dart UI
  └─ com.fittrack_scale_plugin.handler.BodyDataHandler
       ├─ onGetLefuBodyMeasurement(PPBodyBaseModel)   ← Lefu-protocol devices
       │    └─ buildLefuBodyData()
       │         └─ com.lefu.ppcalculate.PPBodyFatModel
       │              └─ initWithUserModel()
       │                   └─ CalculateManager.calculateData()
       │                        └─ CalculateHelper4   → LFBody / libsl.so      (single impedance)
       │                        └─ CalculateHelper4Leg2 / 4TwoArms / 4TwoChannel
       │                        └─ CalculateHelper8   → BhBody270              (10 impedances)
       │                             └─ libbh5BodyComposition.so (JNI)
       └─ onGetDara2BodyMeasurement(QNScaleData)      ← QN-protocol devices
```

`CalculateHelper8.calcuteTypeAlternate8()` writes exactly ten `EnCode` fields and
reads the water outputs back:

```java
iput-wide v, obj, Lcom/besthealth/bh5BodyComposition/BhBody270;->bhZ20KhzRightArmEnCode J
iput-wide v, obj, ...                                   ->bhZ20KhzLeftArmEnCode J
iput-wide v, obj, ...                                   ->bhZ20KhzTrunkEnCode   J
iput-wide v, obj, ...                                   ->bhZ20KhzRightLegEnCode J
iput-wide v, obj, ...                                   ->bhZ20KhzLeftLegEnCode  J
   (repeated for 100 kHz)
iget v, obj, ...->bhWaterKg      ; -> PPBodyFatModel.setPpWaterPercentage(F)
iget v, obj, ...->bhWaterKg      ; -> PPBodyFatModel.setPpWaterKg(F)
iget v, obj, ...->bhWaterECWKg   ; -> PPBodyFatModel.setPpWaterECWKg(F)
iget v, obj, ...->bhWaterICWKg   ; -> PPBodyFatModel.setPpWaterICWKg(F)
```

**The 8-electrode device path uses the BestHealth engine (`bh5` build), not the
Lefu linear model.** Note `setPpWaterPercentage` is fed `bhWaterKg` — the vendor
reuses the mass field for the percentage.

### Body Pod 2 conclusion

The Pod 2 speaks the Lefu frame protocol (`CF`/`BE`/`DF`) over the `FFF0/FFF1/
FFF2/FFF4` GATT layout, and the app exposes only two measurement handlers, of
which `onGetLefuBodyMeasurement` is the Lefu-protocol one — so it enters there.
Being 8-electrode, it lands in `CalculateHelper8` → `BhBody270` (bh5).

*(Confidence: the `CalculateHelper8 → BhBody270` link is read directly from
bytecode and is certain. The entry point being `onGetLefuBodyMeasurement` follows
from the matching frame format and the absence of a third handler — high
confidence, but not proven by tracing a live session.)*

**Resolved: the exact `bhProduct` value.** `bhProduct` is not baked into the
library — it is the `int` argument of `CalculateHelper8.calcuteTypeAlternate8`,
chosen from `PPDeviceCalcuteType`. That enum comes from a device table shipped
as an app asset, not from a cloud fetch:

```
assets/fittrack_lefu20240716.config
  base64-decode twice                 -> 3,296 bytes
  AES-128-ECB, key = md5(appKey+secretKey).hexdigest()[10:26]
  (appKey/secretKey are the Lefu SDK constants, recovered from the DEX)
  -> JSON array of device records
```

The record `"Body Pod 2"` carries **`deviceCalcuteType = 13`**, i.e.
`PPDeviceCalcuteType.Alternate8_4`, which the Kotlin dispatcher maps to native
**`product = 6`**. The older `"Body Pod"` is `7` (`Alternate8_0`) →
`product = 4`. Every result in §8 below is for **product 6**.

| calcuteType | enum | product |
|---|---|---|
| 7 | `Alternate8_0` | 4 (Body Pod v1) |
| 8 | `Alternate8_1` | 3 |
| 11 | `Alternate8_2` | 7 |
| 12 | `Alternate8_3` | 5 |
| 13 | `Alternate8_4` | **6 (Body Pod 2)** |

---

## 3. What `DF` actually is — confirmed

`BhBody270` carries, for every channel, an encoded and a decoded pair:

| Field pattern | Type | Meaning |
|---|---|---|
| `bhZ{20,100}Khz{RightArm,LeftArm,Trunk,RightLeg,LeftLeg}EnCode` | `J` (long) | **encrypted / encoded impedance** |
| `…DeCode` | `F` (float) | decoded impedance in ohms |
| `…EnCodeLast` / `…EnCodeNew` | `J` | previous/current sample |

This matches the earlier wire-level finding: 10 records = 5 segments × 2
frequencies, with 5 at `i1=0` and 5 at `i1=1`, in wire order
**`[RA, LA, TR, RL, LL]`**. The decoder lives in the native library, so no key is
needed to *use* it — only to re-implement it.

---

## 4. Body water — two completely different code paths

### (a) 8-electrode — your Pod 2

Computed by `BhBody270` / `libbh5BodyComposition.so` from all ten impedances.
Outputs are separate fields, not a fixed ratio:

- `bhWaterKg`, `bhWaterRate`
- **`bhWaterECWKg`** (extracellular)
- **`bhWaterICWKg`** (intracellular)
- plus `…Level` / `…ListMin` / `…ListMax` reference bands

So for the Pod 2 the claim "water is a hardcoded constant" is **not** correct:
ECW and ICW are independently modelled from the segmental 20/100 kHz impedances.

### (b) 4-electrode fallback — `libsl.so`

`libsl.so` (Lefu `com.lefu.body_sl.LFBody`) takes a **single** impedance
(`BodyInput` = `{short weight; short height; char age; char sex; char
sportsman; char impedance;}`) and exposes four variants.

`calcu_water0` disassembled exactly:

```
BODY[+4] = (int)(( weight / (age/100)^2 + 5 ) / 10)      ; weight/age index, NOT impedance
water%   = clamp(78.04 - 0.106*BODY[+4] - 0.06742*sex, 20.6, 65.1)
```

`calcu_water1`:

```
water% = clamp(88.72 - 1.1*BODY[+4]/10 - 0.07259*sex, 21.7, 70.2)
```

`calcu_water2` / `calcu_water3` have the same shape with other constants
(`-0.6393`, `-0.5551`). **None of the four reads impedance** — they are
demographic fits (`weight`, `age`, `sex`) with hard clamps.

`CalculateHelper8.filterWater(F)F` is a no-op (`return v1`).

### (c) App-level cosmetic offset

`BodyDataHandler.getFatRateAndMoisture(int sex, double fat, double water)` returns
`Pair(fat - a, water + b)` with

| sex | a (fat) | b (water) |
|---|---|---|
| male | 3.9 | 2.2 |
| female | 3.5 | 2.0 |

Applied after the SDK, clamped at zero.

---

## 5. Other findings

- **Firmware is downloadable.** `libapp.so` contains public GCS URLs, e.g.
  `https://storage.googleapis.com/band_firmware/J2518_V003_9_20260707_fw.zip`.
  The OTA stack is Realtek DFU (`libRtkAesJni.so`), so an image exists for the
  device family — worth checking for a Pod image, which is cheaper than a
  hardware dump.
- **Cloud endpoints exist** (`api.humecare.com`, Cloud Run services) but the
  algorithm runs locally — the APK computes offline, and the SDK is fully
  self-contained.
- **`checkAuthorization`** in the bh libs gates the native calculator; any
  emulation harness must satisfy it.
- Gadgetbridge/openScale remains a useful oracle for frame semantics but does
  **not** implement this algorithm.

---

## 6. Reproducing this

Working scripts (outside the repo, in `/home/agent/workspace`):

| Script | Purpose |
|---|---|
| `dex_dump.py` | field/method/string dump from `classes*.dex` (no external deps) |
| `dex_smali.py` | JVM bytecode disassembly via androguard (`python3.11`) |
| `disasm_lib.py` | AArch64 disassembly with symbol + float-constant resolution |
| `wla25_compare.py` | earlier openScale WLA25 port — **superseded** by §2 |

Setup: `pip install --target=$PYLIB capstone androguard`, then
`PYTHONPATH=$PYLIB python3.11 <script>`.

## 7. Open items

- ~~Extract the exact `Bh5GetBodyComposition270` arithmetic for water / FFM / fat~~
  — **solved, see §8**.
- ~~Confirm which `calcuteType` value the Pod 2 reports, to prove `Alternate8` is
  the branch taken rather than `Alternate8Smooth` / `8_172`.~~ — **solved: 13
  (`Alternate8_4`), read from the decrypted shipped device table — see §2.**
- ~~Confirm the app's `bhProduct` value at runtime~~ — **solved: `product = 6`.**
  The earlier "7 is the only value that yields physiological output" was an
  artifact of probing with the wrong trim table; product 6 is physiological too
  and is the one the app uses.
- Validate against app-displayed ECW/ICW for a known weigh-in (still open: the
  corpus has no screenshot of the app's own numbers, so validation is against
  emulation of the shipping library only).
- Determine whether the product-6 per-channel calibration table is per-unit or
  hardware-generic (only one physical pod in the corpus).

## 8. Solved: the BH270 composition maths

`Bh5GetBodyComposition270` (`libbh5BodyComposition.so` @ `0x2ba0c`) is plain C
whose only externs are `Bh25DecodeImpedance` and `__stack_chk_fail`, so it is
fully emulatable. It was executed under Unicorn against all ten captured
sessions; `bh270.py` reproduces it **bit-exactly, 10/10**.

### Input contract (the JNI wrapper's struct)

| off | field | notes |
|---|---|---|
| `+0x00` | `bhProduct` (byte) | **must be < 8**; 5/6 force `isHome` (derived trunk); **6 = Body Pod 2**; 7 overrides trim to 1.027 |
| `+0x04` | `bhTrimming` (float) | multiplier applied to TBW |
| `+0x08` | flags byte | bit6 = `bhSex==1`, bit5 = `bhIsHome`, bit4 = `bhIsEnhancedRepeat` |
| `+0x09` | `bhHeightCm` (byte) | valid 90–220 |
| `+0x0a` | `bhAge` (byte) | valid 6–99 |
| `+0x0c` | `bhWeightKg`×10 (u16) | valid 10.0–300.0 kg |
| `+0x10…` | 10 × `EnCode` (u32) | `[RA,LA,TR,RL,LL]` × {20,100} kHz, decoded in place |

Invalid weight/height/age or `bhProduct >= 8` sets an error code and returns all
zeros. The symbol table confirms the globals: `heightMSquare5`, `bmi5`, and the
per-product trim tables `z_trim_leFu_CF577/CF597` (+`_2` variants).

### The pipeline, in order (product 6)

For each frequency band the five measured segment impedances are expanded to six
electrode paths (`Impedance5To6` @ `0x2b644`):

```
(Z_RA, Z_LA, Z_TR, Z_RL, Z_LL)
  -> (RL+LL, RA+LA, LA+TR+LL, RA+TR+RL, RA+TR+LL, LA+TR+RL)
```

every path is scaled by its own factor from the product's calibration table
(`z_trim_lEFU_CF597_2`, 12 × f32, global @ `0x5bd58`) with `(int)(v*f + 0.5)`,
and the six paths are folded back to five segments (`Impedance6To5`
@ `0x2b730`). The 6→5 round trip on its own is the identity — the calibration
factors are the entire effect.

Both trunk values are then **derived** rather than measured, because products 5
and 6 force the "home" branch:

```
Z_TR' = trunc(0.4*Z_TR + 48 + 0.006*(RA+LA) + 0.012*(RL+LL))
```

The calibrated, derived values feed the regression.

### The arithmetic (weights in 0.1 kg, impedances in 0.1 Ω)

```
BMI  = trunc(w / h2)                          h2 = (h_cm/100)^2
TBW  = 542.73 - 6.1519*h + 0.246*w
       + h2 * ( -3350   / Z20trunk
                + 8560  / Z100trunk
                - 35040 / (Z20RA  + Z20LA)
                - 822210/ (Z20RL  + Z20LL)
                + 266460/ (Z100RA + Z100LA)
                + 807250/ (Z100RL + Z100LL)
                + 201.221 )
       - 0.445*BMI
TBW  = TBW * trim
TBW  = clamp(TBW, 0.25*w, 0.725*w)
FFM  = min(round(TBW / 0.733), 0.97*w)
fat  = w - FFM
```

`trim` is the caller's `bhTrimming` (the Kotlin wrapper always passes `1.0f`)
except that product 7 overrides it with a constant `1.027`.

If `bhProduct` is out of range (≥ 8) the routine returns all zeros, and an
unrecognised product makes the impedance terms degenerate to the lower clamp —
**exactly 25.0 % of body weight**, with fat ≈ 66 %. That constant pair is what
a mis-set product looks like, and is the likely origin of the "water is a fixed
value" impression.

### What is actually fixed

- `TBW/FFM = 0.733` **by construction** — FFM is *defined* as TBW/0.733, so
  "water as a fraction of lean mass" is a constant, not a measurement.
- The 12 per-channel calibration factors for product 6 (fixed multipliers, not
  re-read from the raw tables — they were captured from the live routine).
- The derived-trunk coefficients `0.4 / 48 / 0.006 / 0.012`.
- Hard clamps at 25 % and 72.5 % of weight.
- `ICW/TBW` depends on the 20 kHz : 100 kHz impedance ratio, so it is *not*
  pinned: ECW/TBW spans **0.363–0.374** across the ten sessions.

Nothing else. TBW varies with all ten impedances.

### Results on the ten captured sessions (product 6, derived trunk)

| sess | kg | fat% | water% | TBW kg | FFM kg | ECW kg | ICW kg |
|---|---|---|---|---|---|---|---|
| A | 93.60 | 23.7 | 55.9 | 52.3 | 71.4 | 19.0 | 33.3 |
| B | 93.40 | 23.3 | 56.2 | 52.5 | 71.6 | 19.1 | 33.4 |
| C | 103.70 | 26.8 | 53.7 | 55.7 | 75.9 | 20.2 | 35.5 |
| D | 91.75 | 22.0 | 57.2 | 52.5 | 71.6 | 19.7 | 32.8 |
| E | 89.30 | 19.6 | 58.9 | 52.6 | 71.8 | 19.7 | 32.9 |
| F | 87.30 | 22.0 | 57.2 | 49.9 | 68.1 | 18.5 | 31.4 |
| G | 88.80 | 21.6 | 57.5 | 51.1 | 69.6 | 19.0 | 32.1 |
| H | 86.95 | 19.9 | 58.7 | 51.1 | 69.7 | 18.7 | 32.4 |
| I | 89.20 | 25.2 | 54.8 | 48.9 | 66.7 | 17.7 | 31.2 |
| J | 87.00 | 22.5 | 56.8 | 49.4 | 67.4 | 18.1 | 31.3 |

For comparison, the integration's previous single-band equations gave fat
28.8–34.1 % and water 48.2–52.1 % on the same sessions, i.e. roughly +5 points
of fat and −4 points of water.

### The one app-screenshot datapoint (unresolved)

Session A (93.60 kg, 183 cm, male) reads **25.5 % body fat** in the Hume app.
Running the same input through each plausible pipeline:

| pipeline | TBW kg | fat % | water % |
|---|---|---|---|
| calibration + derived trunk (**product 6, this port**) | 52.3 | 23.7 | 55.9 |
| calibration, measured trunk | 55.7 | 18.8 | 59.5 |
| no calibration, derived trunk | 49.9 | 27.2 | 53.3 |
| no calibration, measured trunk | 51.5 | 24.9 | 55.0 |
| previous integration, low band | — | 30.6 | — |
| previous integration, high band | — | 24.6 | — |

25.5 % body fat corresponds to TBW ≈ 51.1 kg. **No native variant lands exactly
on it**; the closest is "no calibration, measured trunk" at 24.9 %.

The product-6 pipeline is what the shipped device table *and* the emulator agree
on, so it is what ships in `bh270.py` — it was not bent to fit one number. The
residual ~1.8 points is therefore an app-side step that has not been found: a
display adjustment in `PPBodyFatModel` / `getFatRateAndMoisture`, a second
weighting, or the app showing a different metric than `w − FFM`.

Discriminating evidence that would settle it, in order of value:
1. An app screenshot showing **ECW and ICW** for a session whose DF frames are
   captured — the ECW/ICW ratio separates these variants.
2. The app's **water %** for session A (the port says 55.9 %).
3. Confirmation of whether the app rounds/offsets body fat at display time.

### Working scripts

| Script | Purpose |
|---|---|
| `bh_emu.py` | Unicorn harness: loads the `.so`, applies `RELATIVE`/`JUMP_SLOT`/`GLOB_DAT` relocs, runs BH270 |
| `bh270.py` | pure-Python port of the recovered model (bit-exact vs the emulator) |
| `bh270_run.py` | session table from the captured DF frames |

## 9. App-layer decompilation (2026-12-17)

Decompiled `classes6.dex` (androguard 4.1.3) to recover what the Android app
does around the native call. This **supersedes the guesses at the end of §8**
(a display adjustment in `getFatRateAndMoisture` is now ruled out).

### The real call path

```
BodyDataHandler.buildLefuBodyData(PPBodyBaseModel, AppMode, FTUser)
  ← PPBodyFatModel
    ← CalculateManager.calculateData(...)        dispatch on deviceCalcuteType
      ← CalculateHelper8.calcuteTypeAlternate8(model, int)
        ← BhBody270.getBodyComposition()         JNI -> libbh5BodyComposition.so
```

Dispatch table recovered from `CalculateManager.calculateData`:

| deviceCalcuteType | helper | arg |
|---|---|---|
| Alternate8_0 | CalculateHelper8 | 4 |
| Alternate8_1 | CalculateHelper8 | 3 |
| Alternate8_2 | CalculateHelper8 | 7 |
| Alternate8_3 | CalculateHelper8 | 5 |
| **Alternate8_4** (Body Pod 2) | **CalculateHelper8** | **6** |
| Alternate8_5 | CalculateHelper8Smooth | 1 |

So **`bhProduct = 6` is confirmed in Java**, independently of the decrypted
device table in §2.

### Struct fields the app fills

| field | value |
|---|---|
| `bhAge` | `user.age` |
| `bhHeightCm` | `keepPoint1f(heightCm / 1.0f)` |
| `bhWeightKg` | `weight / 100.0f` |
| `bhSex` | `BhSex.ordinal()` |
| `bhZ20/100*EnCode` | **the raw encoded words**, not ohms |
| `bhProduct` | the int from the dispatch table = 6 |
| `bhTrimming` | **1.0f** (the 1.027 override is *not* used) |
| `bhIsHome` | **false** — the app does **not** ask for a derived trunk |
| `bhIsEnhancedRepeat` | false |
| `bhSmoothlyK` | 1.0 |

The emulator shows `flags` 0 and 1 produce byte-identical output at product 6,
so the `bhIsHome` flag is inert here — the derived-trunk branch is reached by
the library's own product rule, not by this flag.

### Post-processing after the native call

- `setPpFat(filterFat(bhBodyFatRate))` — `filterFat` is a banding shim: it
  returns any fat **> 10 % unchanged**; the 1.5/4/5/7/8-point steps only apply
  to implausibly low values. **It does not touch a value like 21.4.**
- `setPpWaterPercentage(keepPoint1f(bhWaterKg / bhWeightKg * 100))`
- `setPpBMR(bhBMR)` — taken straight from the native struct
- `setPpBodyAge` / `setPpVisceralFat` — from the model, not recomputed here
- `filterWater(float)` is the identity function.

### `getFatRateAndMoisture` — ruled out

`BodyDataHandler.getFatRateAndMoisture(int, double, double)` does apply a
sex-dependent offset:

| sex | fat | water |
|---|---|---|
| male | `max(fat − 3.9, 0)` | `max(water + 2.2, 0)` |
| female | `max(fat − 3.5, 0)` | `max(water + 2.0, 0)` |

**But the lefu path never calls it.** `buildLefuBodyData` reads `getPpFat()` and
`getPpWaterPercentage()` directly. Those constants belong to the QN/other-vendor
path (`onGetDara2BodyMeasurement`). Any theory built on them is dead.

### Derived metrics, decompiled

`CalculateUtil.calcuteBodyAge(float fat, int age)`:

```
raw   = age - 5 + slope * (fat - 22)      slope = 0.7 (fat >= 22) / 50/29 (fat < 22)
bodyAge = clamp(raw, age - 8, age + 5)
```

At age 34 that is a range of **26…39**, and 26 is the *floor* — every fat value
below ≈ 20.8 % returns 26.

`BodyDataHandler.calculateBasalMetabolicRate(double, double, int, int)`:

```
BMR = 13.587*w + 9.613*h - 3.351*age + 674 + (sex == 2 ? 396 : 0)
```

For (89.3, 183, 34) that is **3533**, not 1915 — so this helper is not what the
app displays either.

### What the library actually returns for the app's own parameters

Running the real `libbh5BodyComposition.so` under Unicorn with the exact struct
the app builds (product 6, trimming 1.0, isHome false, age 34, h 183,
w 89.15, the 15:21 encoded words):

| field | library | `bh270.compose()` | app |
|---|---|---|---|
| BodyFatKg | 19.1 | 19.1 | 20.4 |
| WaterKg | 51.4 | 51.4 | ~51.0 |
| ICW | 32.5 | 32.5 | 32.5 |
| ECW | 18.9 | 18.9 | 18.5 |
| FFM | 70.1 | 70.05 | ~68.9 |

**The port is faithful to the library under the app's parameters.** The app's
22.8 % is therefore *not* what this code path produces from the captured frames.

### Why the app's own numbers cannot all be right

First, the reading itself: the app weigh-in happened **60-120 s after** the
15:21 session, and it reports 89.3 kg where the frame says 89.15 kg. **It is a
separate measurement, not a replay of the captured frames.** Our two real
readings bracket it on every metric:

| reading | fat % | TBW kg | ICW | ECW |
|---|---|---|---|---|
| 08:09 session, 88.75 kg | 23.2 | 50.0 | 32.1 | 17.9 |
| **app, 89.3 kg** | **22.8** | **51.0** | **32.5** | **18.5** |
| 15:21 session, 89.15 kg | 21.4 | 51.4 | 32.7 | 18.7 |

TBW spans 48.9-52.6 kg across the ten-session corpus at near-identical weights,
so a 0.4-0.9 kg shift between consecutive weigh-ins is ordinary. **The 22.8 %
is not evidence of an algorithm difference** — the earlier 0.733/0.740
arithmetic is downgraded accordingly.

The derived metrics are a separate question and still do not reconcile:

- body age 26 = the **clamp floor** of `calcuteBodyAge` (only reachable for
  fat ≤ 20.8 % at age 34) — *if* that helper is what feeds the display
- BMR 1915 is 56 kcal above Katch-McArdle at the app's own fat (370 + 21.6 ×
  68.94 = 1859), so its BMR formula is still unidentified
- displayed fat **22.8 %** (fat mass 20.4 kg), internally consistent with itself

No body-composition API endpoint exists in the dex (only Firebase remote config,
Klaviyo, and lefu/yolanda OTA hosts), so the computation is local.

### Next steps

1. Paste the capture-CSV rows for 15:15-15:30 on 2026-12-17. The app's weigh-in
   is its own `session_id` with its own `df` frames; decode those and run the
   library. If it returns 22.8 %, the loop closes with no timing effort.
2. Failing that, dump every `PPBodyFatModel` getter and see which one the UI
   binds to for fat, BMR and body age.

## 10. The three derived metrics, recovered (2026-12-17)

All three numbers the port got wrong are now derived from shipped code rather
than approximated. Two are proven; the third rests on one app datapoint.

### 10.1 BMR — proven, 10/10 sessions

`Bh5GetBodyComposition270` @ `0x2ce18` of `libbh5BodyComposition.so`:

```
  ldur x8, [x29, #-0x38]      ; arg1 = composition struct
  ldr  h1, [x8, #0x1e]        ; FFM as uint16, 0.1 kg units
  ucvtf s0, s0                ; (float)ffm10
  fmov s1, #0x400A3D71        ; 2.16
  fmul s0, s0, s1
  fmov s1, #0x43B90000        ; 370.0
  fadd s0, s0, s1
  fcvtzs w8, s0               ; truncate toward zero
  strh w8, [x9, #0x1c]        ; arg2+0x1c = BMR
```

So **`BMR = trunc(370 + 2.16 × FFM_0.1kg)`**, i.e. Katch-McArdle with
truncation. Checked against the library on all ten captured sessions: exact
10/10 (e.g. FFM 71.6 kg → **1916**; rounding would give 1917).

The app's 1915 corresponds to FFM 71.5 kg, i.e. its own (later) reading — not
our 70.1 kg.

### 10.2 Visceral fat — proven constant

Also in `Bh5GetBodyComposition270` @ `0x2cd08`:

```
  mov  w8, #9
  strb w8, [x9, #8]      ; arg2+0x08 = visceral fat level
```

**The firmware hardcodes 9** for this path; it is not derived from body
composition at all. Confirmed by reading the struct back on all ten sessions —
`arg2+0x08` is 9 every time, across 86.95-103.70 kg and 19.6-26.8 % fat — and
the app displays 9. `BodyDataHandler` copies it straight through
(`setPpVisceralFat(bhVFAL)`), so the BMI index the port invented was wrong by
construction.

`libsl.so` also exports `calcu_vfal0..3` (quadratic in BMI, clamped 1-30), but
no library on this path references them and `cppVisceralFatList` has no JNI
symbol anywhere — they belong to the `LFBody`/"sl" device family, not the Pod 2.

### 10.3 Body age — matches the app, one datapoint

`CalculateUtil.calcuteBodyAge` decompiled from `classes6.dex`. Note the call
site in `BodyDataHandler.buildLefuBodyData`:

```
  getPpBMI()  -> v15
  getPpAge()  -> v0
  calcuteBodyAge(F, I)  -> setPpBodyAge
```

The first argument is **BMI, not body fat** — an earlier note in this file got
that wrong and concluded the app fed it ~26.3 % fat. It is BMI 26.6.

Constants, from the method's `const` operands: threshold **22.0**, slopes
**10/7** (at or above) and **50/29** (below), clamps **5.0** and **8.0**,
rounding offset **0.005**, then `float-to-int`.

```
bmi >= 22:  raw = age - 5 + (22 - bmi) * (10/7)
bmi <  22:  raw = age - 5 + (bmi - 22) * (50/29)
            age = clamp(raw, age - 8, age + 5)
            return int(age + 0.005)
```

At BMI 26.6 / age 34 this gives raw 22.43 → clamped to **26**, which is exactly
what the app displays. At age 52 / BMI 31.1 it gives **44** (`age - 8`).

**Caveat:** this function saturates at the floor for BMI above about 24.1, so
`26` is reproduced by construction and a single datapoint cannot distinguish it
from a constant. The alternative native candidate — `arg3+0x08`, which is 26 on
this session but does not track age — is not wired to any model field that
`buildLefuBodyData` reads, so `calcuteBodyAge` is the defensible choice. If the
app ever shows a non-floor body age, re-derive before trusting this.

### 10.4 Where this lands

| metric | before | now | app |
|---|---|---|---|
| BMR | 1856 (`370 + 21.2·FFM`, rounded) | **1884** | 1915 (FFM 71.5) |
| visceral fat | 12 (`BMI·0.54 − 2.5`) | **9** | 9 |
| metabolic age | 30 (`age + (fat − 25)·1.03`) | **26** | 26 |

Implemented as pure functions — `bh270.bmr_kcal()`,
`bh270.PRODUCT6_VISCERAL_FAT`, `bia.body_age()` — so they run in Home Assistant
with no native library, exactly like the Blue2Scale equations. Tests:
`test_bmr_is_the_firmware_expression`,
`test_visceral_fat_is_the_firmware_constant`,
`test_body_age_is_computed_from_bmi_not_body_fat`.


