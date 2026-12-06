# Changelog

## 0.2.22 - 2026-12-06

- Add optional single-phase grid-based load balancing and a separate device with status, calculated current, contract and automatic switch.
- Default source Hager Flow; allow manual grid meter selection with fresh Flow fallback for a net sensor.
- Configurable contract and reserve; respect live installer current limits, fresh measurements and confirmed cloud writes.
- No battery-specific configuration or controls. Automatic operation is opt-in and experimental; hardware qualification remains pending.
- Preserve the myHager login fix and existing charging controls. Restart Home Assistant after updating.

## 0.2.21 - 2026-11-03

- Include the corrected Buy Me a Coffee destination (`herbru01d`) in the final
  release read by HACS, not only on the repository's default branch.
- Use valid HTML buttons with explicit dimensions and a visible text link;
  update the README's final-release information and use absolute image and
  documentation URLs for HACS rendering.
- Integration runtime code is unchanged from 0.2.20, including the qualified
  myHager authentication fix and all existing current-control safeguards.

## 0.2.20 - 2026-11-03

- Final release of the myHager authentication fix from 0.2.20b6. The integration
  version and GitHub release are now stable, available without enabling beta
  versions in HACS. Runtime code is unchanged from the tested 0.2.20b6 release.
- Includes the existing telemetry, diagnostics and independent artwork from
  the 0.2.20 prereleases. The optional current-control feature retains its
  experimental label and existing safeguards; this release adds no hardware
  qualification claims.
- Update Hager Local in HACS and restart Home Assistant. If prompted, reconnect
  with the existing myHager password.

## 0.2.20b6 - 2026-11-03 (prerelease)

### Fixed

- Restore myHager sign-in and reauthentication after Hager Energy changed its
  SAML handoff to a JavaScript-rendered `kcContext.samlPost` page. Valid account
  credentials previously ended with an unexpected-response error at
  `auth.hagerenergy.com/realms/customer/broker/after-post-broker-login`.
- Read the handoff's string fields without running JavaScript, including trailing
  commas and escaped values. Only the existing HTTPS Hager assertion endpoint
  is accepted; the classic HTML form flow remains supported.
- Add offline authentication regressions covering both complete login flows,
  malformed data, optional RelayState and rejection of untrusted destinations.

### Updating

- Update Hager Local in HACS (enable beta versions for this prerelease), then
  restart Home Assistant. Reauthenticate with the existing myHager password if
  the repair prompt remains. No password reset is required by this fix.
- This remains a beta, preserving the qualification status of 0.2.20's existing
  current-control features. Charger settings and controls are unchanged.

## 0.2.20b2 - 2026-09-12 (prerelease)

### Added

- 14 read-only sensors: per-phase power/energy (6), installer limits (2),
  configured solar ratio, configured fallback current, reference voltage,
  key-position code, charging summary and received-or-cached weekly profile.
- Eight reported diagnostic flags: connection, working state, pending current,
  RFID reader, authentication requirement, phase switching, physical cable lock
  and charge cancellation.
- Privacy-minimized Home Assistant diagnostics with explicit field allow-lists.
- Offline tests covering malformed data, privacy, entity factories and labels.
- English/French translations and a public feature/limitation guide.

### Behaviour and limitations

- No additional network requests or new configuration writes. Existing entities
  and controls keep their unique IDs and behaviour.
- Missing/invalid readings remain unknown, not zero or false. Inactive phase
  L2/L3 measurements are disabled by default on single-phase installations.
- A received/cached profile is explicitly not a confirmed live schedule.
- Advanced setting writes, schedule editing, session-history retrieval,
  WebSocket and direct Modbus control are not part of this release.
- Current-command hardware validation remains pending; stable 0.2.19 is retained.

## 0.2.20b1 - 2026-09-12 (prerelease)

### Added

- Experimental Witty Solar type 6 current-limit number with English/French names.
- Whole-ampere operating limits within fresh installer bounds, capped at 6-32 A.
- A single-field cloud write (`maxChargeCurrent`) with mandatory readback,
  pending/offline checks, bounded timeout and per-wallbox command serialization.
- Rejection of malformed/unknown bounds, duplicate writes and concurrent requests;
  no optimistic success, uncertain-write retry or automatic restoration.
- Read-only, single-request Modbus TCP diagnostic CLI (FC03 only).
- Offline unit/binding/protocol tests and a dedicated GitHub Actions workflow.
- Technical notes distinguishing cloud settings from actual vehicle current and
  Witty Plus register documentation from unverified Witty Solar compatibility.

### Validation status

- Physical current-setting behaviour is not yet confirmed. Keep this a beta.
- The investigated port 502 accepted TCP connections but reset the read probes;
  no valid register response was obtained and no Modbus write was attempted.
- Stable `0.2.19` remains available; no existing entity unique IDs are changed.

## 0.2.19

Expanded `witty solar` support with stable runtime controls and improved startup behavior.

### Added

- Solar charge mode selection from Home Assistant:
  `Boost`, `Solar only`, `Solar minimum`, `Solar delayed`
- Wallbox settings from Home Assistant:
  cable lock, fallback charging, LED intensity and solar holding time
- Home power sensor on the `Flow EMC`
- Local cache hydration to keep the last known wallbox profile across restarts

### Fixed

- Startup cases where entities could stay `unknown` until the integration was reloaded
- Grid and photovoltaic power sourcing to use the live Flow / E3DC status data
- Hager reauthentication handling for `reAuthToken`
- Witty Solar charge-mode payloads so `Solar minimum` and `Solar delayed` use the values accepted by Hager
- EVSE update payloads so generic wallbox setting changes work reliably from Home Assistant
- Switch handling so `BOOST` and `Flow disconnected` controls each keep the correct `turn_off` action

## 0.2.0

Initial public release of `Hager Local` for Home Assistant.

### Included

- Support for Hager `witty solar`
- Discovery of the linked `Flow EMC`
- Discovery of the photovoltaic meter when exposed by Hager
- `BOOST` control from Home Assistant
- Sensors for charger status, charging power, solar power, grid power and energy
- Login through the `myHager / flow` web account flow
- HACS custom repository support

### Support

[![Buy Me a Coffee](https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png)](https://www.buymeacoffee.com/hebrru)
