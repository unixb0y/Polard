# PETLIBRO Air WiFi (PLAF108) – MQTT protocol

From a relay capture on 2026-12-12 (firmware 2.0.14, hardware 1.0.0): start-up, a scheduled
meal, a manual feed, plan edits from the app, the light switched off and on. Matches the Granary
(PLAF103) notes in [ethayer/petlibro-local](https://github.com/ethayer/petlibro-local)
`docs/mqtt-protocol.md`. The capture itself (`air-capture/traffic.jsonl`) stays outside the repo.

## Connection and topics

| | |
|---|---|
| Broker | `mqtt.us.petlibro.com:1883`, plain MQTT 3.1.1, keepalive 100 s |
| Login | per-device username + password, client id = serial (`AF04…`) |
| Subscribes | `dl/PLAF108/<SN>/device/+/sub` |
| Publishes | `dl/PLAF108/<SN>/device/<kind>/post`, kinds `ntp`, `heart`, `event`, `service` |

Same scheme as the Polar: `.../post` = device → cloud, `.../sub` = cloud → device. Every cloud
message carries `ts` (ms) and usually a `linkId` (32 hex chars).

## Start-up (cloud's answers in →)

1. `ntp/post` `NTP` → `ntp/sub` with `code` 0, `calibrationTag`, `timezoneOffsetSeconds`, the next
   two DST transitions and `timezone`. Identical fields to the Polar. Repeated later (seen after
   73 min, answered with `calibrationTag: true`).
2. `heart/post` `HEARTBEAT` {`count`, `rssi`, `wifiType`} every 2 min. No answer.
3. `event/post` `ATTR_PUSH_EVENT` with the full state → echo `{cmd, msgId, code: 0}` on `event/sub`.
4. `event/post` `GET_FEEDING_PLAN_EVENT` → `event/sub` with `code` 0 and the full `plans` list.
5. `event/post` `DEVICE_START_EVENT` {`pid`, `mac`, `hardwareVersion`, `softwareVersion`} → echo.
6. Cloud, unprompted: `service/sub` `DEVICE_CONFIG_SYNC` {`mqttAddr`, `httpsAddr`} and
   `FEEDING_PLAN_SERVICE` with the full list. The device acks both on `service/post`.
7. `event/post` `DEVICE_LOG_REPORT_EVENT` {`logs`}. No answer.

## State: `ATTR_PUSH_EVENT`

Full set at start-up, later only the changed keys. Seen keys:

| Key | Seen | Meaning |
|---|---|---|
| `powerMode` | 1 | |
| `powerType` | 2 | 2 = battery, 3 = mains, 1 = no battery (petlibro-local, Granary) |
| `electricQuantity` | 80 | battery % |
| `batteryState` | `USING` | |
| `surplusGrain` | true | food left in the hopper |
| `motorState` | 2 | |
| `wifiSsid` | | |
| `enableLight`, `lightSwitch`, `lightAgingType` | true, true, 1 | indicator light |
| `powerDownStartTimeUtc`, `powerDownEndTimeUtc` | `00:00` | |

## Feeding plans: `FEEDING_PLAN_SERVICE` (cloud → `service/sub`)

Weekly recurring plans, **times and weekdays in UTC**. The list replaces the device's whole list;
`plans: []` clears it. Seen from the app: once a clear followed 2 s later by the full list (right
after the manual feed, before the edits), and then each edit as just the full list, without a
clear. There is no lid, so unlike on the Polar a clear has nothing running to cancel.

```json
{"cmd": "FEEDING_PLAN_SERVICE", "msgId": "<32 hex>", "plans": [
  {"planId": 6122542, "executionTime": "20:00", "repeatDay": [7,1,2,3,4,5,6],
   "enableAudio": true, "audioTimes": 2, "grainNum": 1, "syncTime": 1797108840000}]}
```

- `repeatDay`: 1 = Monday … 7 = Sunday, as **UTC** weekdays: a 00:00 Berlin plan is 23:00 UTC on the
  previous day, so its days shift by one (the app sends `[6,7,1,…]` for it).
- `syncTime`: ms, set to the edit time for a changed plan; the others keep theirs.
- `skipEndTime` (optional, ms): the plan is skipped until then ("skip today" in the app). Dropped
  from a plan when it's edited.
- 8 plans (≈1.6 KB) were accepted.
- Device ack on `service/post`: `{cmd, code: 0, msgId, plans: [{planId, syncTime}, …]}`.

## Feed now: `MANUAL_FEEDING_SERVICE` (cloud → `service/sub`)

```json
{"cmd": "MANUAL_FEEDING_SERVICE", "msgId": "<32 hex>", "grainNum": 2}
```

Device ack `{cmd, code: 0, msgId}` on `service/post`, then `GRAIN_OUTPUT_EVENT` with the **same msgId**.

## Feeding progress: `GRAIN_OUTPUT_EVENT` (device → `event/post`)

| Field | Scheduled | Manual |
|---|---|---|
| `type` | 1 | 2 |
| `planId` | the plan | absent |
| `msgId` | the device's own | the command's |

Two messages per feed: `execStep` `GRAIN_START` (`finished` false, `actualGrainNum` 0,
`expectGrainNum` n), then `GRAIN_END` (`finished` true, `actualGrainNum` n). Also `retried`,
`execTime`. 1 portion took ~4 s, 2 portions ~6 s. The cloud echoes each:
`{cmd, msgId, code: 0, execStep}` on `event/sub`.

After each feed: `DEVICE_LOG_REPORT_EVENT` with `LOG_HW_STATE_RECORD` /
`MICRO_SW_TURN_STATE` state 1 (the motor's switch).

## Settings: `ATTR_SET_SERVICE` (cloud → `service/sub`)

The app sent the light settings, each time followed by a second message without `lightSwitch`:

```json
{"cmd": "ATTR_SET_SERVICE", "msgId": "<32 hex>", "lightSwitch": false, "lightAgingType": 1,
 "lightingStartTimeUtc": "07:00", "lightingStartTime": "08:00",
 "lightingEndTimeUtc": "19:00", "lightingEndTime": "20:00", "filterLedSwitch": true}
```

Device ack `{cmd, msgId, code: 0}` on `service/post`, then `ATTR_PUSH_EVENT` with the changed
keys (`enableLight`, `lightSwitch`, …), echoed by the cloud.

## Not seen yet

Hopper empty / low food (`surplusGrain` false?), a jam or error event, power switching to mains,
firmware updates (blocked by the relay).
