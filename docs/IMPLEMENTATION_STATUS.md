# Current implementation status

## Base and Away stations

The station network works independently of the rocket firmware. Use **Missions** on a trusted LAN to publish a mission at Base and join from GS1–GS4. The eight-character code appears beside the mission name. Discovery, manual addresses and full invite links are supported.

| Feature | Available now |
| --- | --- |
| Station connections | Telemetry and Video roles report their own status. Network details shows the listening port, including any fallback selected after a conflict. Base can assign station numbers and antenna locations. |
| Telemetry | Base can display a specific receiver or use Best connection. Observations retain the receiver identity, timing and original data. |
| Operator messages | Base can message one or more Away stations. Away can reply to Base. Each receiving app confirms delivery. **Messages** controls status-bar alerts and background desktop notifications. Operators use handheld radios for voice. |
| Video | Base receives H.264 previews and primary streams over SRT. Double-click an Away thumbnail to promote its channel. |
| Antenna control | In the main Base telemetry window, select a GS below Diagnostics. **Take control** gives Base control of that antenna. Away can request its return. Control reverts to Away on disconnect or after three seconds without renewal. |
| Antenna orientation | Virtual pointers report simulated angles. Physical pointers show the last target sent by Away. Hold ends tracking updates. A move already in progress may continue. |
| LTU-XR | The top-bar **LTU-XR** window shows the managed radio and associated peer, signal at both ends, capacity and traffic. The operator can mark the physical end. The Base dashboard shares these readings. Station heartbeat RTT measures the application link. |

Other workspaces support local recordings and replay, portable flights, OpenRocket simulation, virtual pointer rehearsal and Iris APRS reception through Dire Wolf.

## Remaining work

| Item | Evidence or implementation needed |
| --- | --- |
| Base uplink and Iris board selection | Firmware must define the uplink switch and Sustainer/Booster selection. These controls stay disabled. |
| Attitude and flight events | The serial decoder provides gyro integrals. A measured pose needs a documented orientation source. Ignition, motor burning and parachute deployment need explicit fields. Reference playback uses simulation events. |
| Canards and fin tabs | The UI can display named feedback. Mapping the four legacy servo readings and enabling individual controls require a verified firmware contract. |
| Pointer hardware | Measured angles, completion feedback, mechanical homing and a physical stop require support from the pointer board. |
| Sensor fusion | Best connection selects one receiver. Combining observations requires timing alignment and a validated fusion method. |
| Radio management | LTU configuration and analog receiver tuning need device interfaces. |
| Field acceptance | A local rehearsal with Base and four virtual Away pointers covers joining, selection, control handoff and timeout. Physical boards, pointer mechanics, cameras, APRS and the four radio paths still need field checks. |

See the [operator guide](OPERATOR_GUIDE.md) for setup and the [station guide](V0A_STATION_MODES.md) for layouts and hardware assignments.
