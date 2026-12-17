---
title: "Hume app decompile: product 6 confirmed, display offsets ruled out"
author: Nathan
date: 2026-12-17
branch: fix/body-pod-2-native-bia
id: l-28acfb53
scope: repo
status: active
src: agent
touches:
  - docs/APK_ALGORITHM_FINDINGS.md
---

The app's Android layer confirms bhProduct=6 independently (CalculateManager.calculateData maps PPDeviceCalcuteTypeAlternate8_4 -> CalculateHelper8.calcuteTypeAlternate8(model, 6)). The app passes the raw encoded impedance words, bhTrimming=1.0, bhIsHome=false, bhSmoothlyK=1.0, and is inert on the isHome flag. BodyDataHandler.getFatRateAndMoisture (fat-3.9/water+2.2 male) is the QN path and is never called for this device, so do not use it to explain app-vs-port gaps. filterFat returns fat >10 unchanged. Running the real .so with the app's exact struct reproduces bh270.compose() (fat 19.1kg, water 51.4kg, ICW 32.5), so the port is faithful and the app's 22.8% cannot come from this path with the captured frames.
