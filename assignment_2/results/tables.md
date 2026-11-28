### E1 - Strategy comparison (8 patients, 300-s window, WAN)

| Strategy | Execution time (s) | Response time (s) | Alarm latency (s) | Data sent to cloud (MB) | ECGs in cloud | Executed as |
|---|---|---|---|---|---|---|
| Local (no offloading) | 0.440 ± 0.030 | 0.440 ± 0.030 | 0.019 ± 0.025 | 0.00 | 0.0 | local |
| Full offloading | 0.124 ± 0.008 | 0.687 ± 0.004 | 0.687 ± 0.004 | 1.16 | 8.0 | full |
| Partial offloading | 0.463 ± 0.143 | 0.506 ± 0.138 | 0.011 ± 0.002 | 0.25 | 1.8 | partial |
| Auto (decision engine) | 0.466 ± 0.050 | 0.467 ± 0.050 | 0.007 ± 0.002 | 0.00 | 0.0 | local |

### E2 - Scaling (execution / response time in s, WAN)

| Patients | Local | Full | Partial |
|---|---|---|---|
| 1 | 0.029 / 0.030 | 0.031 / 0.120 | 0.031 / 0.103 |
| 4 | 0.198 / 0.199 | 0.068 / 0.365 | 0.136 / 0.234 |
| 8 | 0.499 / 0.500 | 0.124 / 0.757 | 0.404 / 0.480 |
| 16 | 0.859 / 0.860 | 0.265 / 1.353 | 0.697 / 1.193 |

### E3 - Response time (s) per network

| Network | Local | Full | Partial | Auto | Auto chose |
|---|---|---|---|---|---|
| LAN 2 ms, 1 Gbit/s | 0.445 | 0.613 | 0.478 | 0.412 | local |
| WAN 30 ms, 100 Mbit/s | 0.493 | 0.701 | 0.546 | 0.438 | local |
| 4G/LTE 80 ms, 10 Mbit/s | 0.427 | 1.581 | 0.445 | 0.446 | local |

### E4 - Partial offloading split

| ECG share on edge | ECGs in cloud | Execution (s) | Response (s) |
|---|---|---|---|
| 0 % | 8 | 0.119 ± 0.005 | 0.631 ± 0.077 |
| 25 % | 6 | 0.189 ± 0.016 | 0.628 ± 0.013 |
| 50 % | 4 | 0.376 ± 0.004 | 0.531 ± 0.011 |
| 75 % | 2 | 0.360 ± 0.012 | 0.365 ± 0.012 |
| 100 % | 0 | 0.482 ± 0.006 | 0.483 ± 0.006 |

**Consistency check** - all strategies produced identical clinical results: **PASSED**
