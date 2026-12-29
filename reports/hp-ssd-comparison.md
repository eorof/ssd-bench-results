# SSD benchmarks on the HP

## 1. Tests, sources, and what they measure

These are raw-device fio 3.43 tests on the same HP running Debian 13, with an Intel Core i9-10900. The six configurations include the **same Cisco SSD on two connections**. The Kioxia boot drive was excluded. The Optane did not appear as an NVMe block device and has no results. All speeds below use decimal MB/s. QD is the number of outstanding I/O requests. A p99 latency is the threshold below which 99% of measured operations completed.

**The steady-state core is an adaptation of SNIA SSS PTS 2.0.2, sections 7–10.** The project implements the random IOPS matrix (IOPS), 128 KiB and 1 MiB sequential throughput (TP), latency matrix (LAT), and sustained 4 KiB random writes (WSAT). The TP, LAT and IOPS phases use two sequential preconditioning passes and one-minute measurements. They use SNIA's five-round convergence test, with a range at most 20% of the mean and fitted drift at most 10%. These phases show which rates hold under repeated work. [SNIA SSS PTS 2.0.2](https://www.snia.org/sites/default/files/technical-work/pts/release/SNIA-SSS-PTS-2.0.2.pdf)

**Project-specific conditions.** The runner caps each matrix at eight rounds, uses roughly 75% of the drive for the measurement span, runs one fio job per matrix point, and leaves the device's write-cache setting in place. It attempts host discard before a phase when available. The USB drives start from prior use because they do not expose discard. The WSAT run stops at one hour or four drive capacities written, whichever comes first. Treat the numbers as **PTS-derived results on this HP**. [Benchmark runner](../runners/linux/ssd_bench.py)

| Other test families | Source and purpose |
| --- | --- |
| Reviewer probes and long sequential write trace | Local workloads modeled on published SSD reviews. Short sweeps measure peak and low-QD rates, and a paired workload tests read latency with and without a 15 MiB/s background writer. The long 128 KiB trace stops at two drive spans or 20 minutes and shows changes in sustained write speed. |
| Fixed-span QD sweep and write-and-flush | Local fio tests use the same 16 GiB range starting at 1 GiB. The read sweep takes the median of three runs per depth after a range fill and idle period. The five-minute 4 KiB QD1 write test requests an `fsync` after each write. Both omit discard for the paired Cisco comparison. |
| BootBench and boot-like proxy | The OCP-linked BootBench workload comes from pinned revision `ee1a2b581f14442bdd97d618111e7e8007edcdf3`. The USB paths use the local boot-like proxy, pairing 32 KiB random reads with a rate-limited 128 KiB random writer. |
| 70/30 and datasheet-style extras | The 128 KiB sequential mix draws on Tom's Hardware's SM951 review. The one-hour full-span 4 KiB random QD32 runs draw on Intel's S4520 workload and report the final ten minutes separately. |

The full implementations are in the [benchmark runner](../runners/linux/ssd_bench.py), [QD sweep](../runners/linux/ssd_qd_compare.py), and [follow-up worker](../runners/linux/ssd_bench_job.py). The [scheduler notes](../runners/linux/SSD_SCHEDULER.md) document the supplementary workloads.

## 2. Compare all six configurations

### Read performance on the same 16 GiB range

| Drive and observed link | 128 KiB sequential QD1 | Best sequential, QD1–32 | 4 KiB random QD1 | Best random, QD1–32 | Random-read p99, QD1 → QD32 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Samsung SM951 256 GB · PCIe 3.0 ×4 AHCI | 1,267 MB/s | 1,679 MB/s | 11,691 IOPS | 179,973 IOPS | 96 → 264 µs |
| Intel D3-S4520 480 GB · SATA 6 Gb/s | 294 MB/s | 549 MB/s | 9,855 IOPS | 87,377 IOPS | 126 → 774 µs |
| Solidigm P41 Plus 512 GB · PCIe 3.0 ×4 NVMe | 1,071 MB/s | 2,200 MB/s | 9,945 IOPS | 46,180 IOPS | 187 → 2,179 µs |
| Cisco 240 GB · USB 5 Gb/s UASP | 315 MB/s | 426 MB/s | 5,304 IOPS | 42,227 IOPS | 208 → 1,679 µs |
| Cisco 240 GB · native SATA 6 Gb/s | 415 MB/s | 424 MB/s | 8,412 IOPS | 41,946 IOPS | 173 → 1,778 µs |
| Innodisk USB Drive 3ME 64 GB · USB 5 Gb/s, `usb-storage` | 104 MB/s | 111 MB/s | 1,433 IOPS | 1,527 IOPS | 815 → 21,889 µs |

Each table cell uses the median rate or median run p99 at that depth. The P41's negotiated link was PCIe 3.0 ×4 on this HP, despite the drive reporting PCIe 4.0 capability.

### Steady sequential throughput and random-write saturation

| Drive | 128 KiB steady read / write | 1 MiB steady read / write | 4 KiB QD16 write saturation, run average |
| --- | ---: | ---: | ---: |
| SM951 | 1,600 / 1,061 MB/s | 1,671 / 1,094 MB/s | 44,080 IOPS |
| S4520 | 549 / 507 MB/s | 560 / 499 MB/s | 83,757 IOPS |
| P41 Plus | — | — | — |
| Cisco USB | 426 / 165 MB/s | 428 / 165 MB/s | 7,175 IOPS |
| Cisco SATA | 424 / 165 MB/s | 429 / 165 MB/s | 29,408 IOPS |
| Innodisk USB | 106 / 47 MB/s | 108 / 47 MB/s | 1.24 IOPS |

Throughput entries average the accepted final five rounds. Saturation entries are full-run averages from the separate write trace. The P41's first PTS prefill timed out on both attempts, so those fields are missing. Its reviewer tests, standalone QD sweep, and flush job did complete. Both Cisco connections finished their write-saturation traces, but neither passed the convergence rule for the separate latency and IOPS matrices. The SM951, S4520, and Innodisk did converge on those matrices. The Cisco SATA's completed 128 KiB data came from before the power outage. The 1 MiB and later phases came from the recovery run, which restarted preconditioning.

### 4 KiB QD1 write and flush

| Drive | Writes/s | Median flush | p99 flush | p99.9 flush |
| --- | ---: | ---: | ---: | ---: |
| SM951 | 274 | 3.850 ms | 4.293 ms | 8.978 ms |
| S4520 | 11,747 | 0.073 ms | 0.196 ms | 0.424 ms |
| P41 Plus | 1,034 | 0.518 ms | 9.241 ms | 15.270 ms |
| Cisco USB | 203 | 5.865 ms | 7.766 ms | 8.585 ms |
| Cisco SATA | 210 | 5.734 ms | 6.783 ms | 8.454 ms |
| Innodisk USB | 1.63 | 834.666 ms | 876.610 ms | 943.718 ms |

All six flush results recorded one sync completion per write. The Innodisk completed only 490 writes, so its p99.9 should be read as an indication of the longest observed waits, with very little statistical support for a precise percentile.

### OCP BootBench results

| Drive | BootBench read IOPS | Read workers | Outcome |
| --- | ---: | ---: | --- |
| SM951 | **46,741** | 149 | Completed on rerun after the JSON parser repair |
| S4520 | **9,454** | 37 | Completed |
| P41 Plus | No read sample | — | Timed out after three hours during initialization. The saved prefill recorded **281 GB written at 49.4 MB/s**. |
| Cisco USB | — | — | Used the local boot-like proxy because USB did not expose discard |
| Cisco SATA | **6,770** in a passing trial | 4 | The 30-second trial met the background-rate and read-latency checks. The overall run ended without a score after a later write-rate failure. |
| Innodisk USB | — | — | Used the local boot-like proxy because USB did not expose discard |

The SM951 and S4520 results came from the same pinned workload on non-NVMe drives and are diagnostic. Their archived `bootbench.txt` files give the read IOPS and worker count selected by each run. The Cisco SATA peaked at **9,603 read IOPS with 12 workers**, but both background jobs fell below their minimum rates in that trial. The two Cisco measurements come from `rrbench_sda_4.out.json` and `rrbench_sda_12.out.json`. The P41's write rate comes from `init_write.out.json`.

**Boot-like proxy on USB.** This local test pairs 32 KiB random reads at QD8 with 128 KiB random writes at QD1, targeting 15 MiB/s of writes. The achieved write rate shows the actual background load.

| Drive | Read IOPS | Read p99 | Achieved write rate |
| --- | ---: | ---: | ---: |
| Cisco USB | 8,108 | 5.14 ms | 15.73 MB/s |
| Innodisk USB | 5.6 | 3.37 s | 0.26 MB/s |

## 3. Results that go against the easy ranking

**The P41 Plus won peak sequential reads and nearly tied the Cisco in a 20-minute sequential write.** Its long trace started near 1,500 MB/s after the initial ramp and dropped sharply after about 62 GB of host writes. It then spent most of the run near 116–118 MB/s, below either Cisco connection's roughly 165 MB/s. The shape is consistent with exhausting a fast write cache. The trace shows where the speed changed; it cannot prove cache size or identify the firmware mechanism. The P41 and Cisco USB wrote 197.3 GB and 198.2 GB respectively during their 20-minute runs.

![Six sequential-write traces on the same logarithmic bandwidth axis. The P41 Plus drops sharply around 45 seconds. The SM951 stops at 8:16 after writing 512.1 GB. The other five traces end at the 20-minute cap.](figures/sequential-write-traces.png)

**Full 128 KiB QD16 write traces.** The six traces share a logarithmic bandwidth axis. Thin lines show every one-second fio sample, thicker lines show centered five-sample medians, and vertical markers show where writes end. The Cisco USB and SATA medians nearly overlap around 165 MB/s, so USB is dashed teal and SATA is solid orange. The P41 Plus drops from roughly 1,500 to 116–118 MB/s around **0:45**. The SM951 shows repeated brief write stalls and reaches the two-drive-span limit at **8:16**. The other five runs stop at the **20:00** time limit.

**The S4520 led flush-heavy writes despite its SATA link.** It completed about **11×** as many flushed writes per second as the P41 and had a p99 flush of **0.196 ms versus 9.241 ms**. A bandwidth benchmark can keep many requests in flight. This job waits for a flush after every 4 KiB write, so completion time dominates. The P41's median was much lower than the SM951's, yet its p99 was more than twice as high. That distinction matters when occasional long stalls dominate responsiveness.

**Direct SATA helped the Cisco's first read more than its top speed.** Compared with USB, native SATA gained **32%** in QD1 sequential throughput and **59%** in QD1 random-read IOPS. Peak read rates on both paths were within about 1% of each other. Flush throughput gained about **3%**, while p99 flush latency fell from **7.77 to 6.78 ms**. The paired hardware and fixed-span preparation make this the strongest comparison of the two paths in the batch. It was still one SSD tested in sequence, so small differences lack repeatability across devices or test orders.

**The Innodisk could stream at 47 MB/s and still take nearly a second to flush a small write.** It also fell to about **1.24 IOPS** during sustained 4 KiB random writes without per-write fsync. The slowdown therefore appears in two different small-write workloads. The results show the behavior of this stick and its USB path together. They do not isolate the flash, controller, and transport contributions.

## 4. What the averages hide

### More queue depth can buy latency without much throughput

The Innodisk's 4 KiB reads rose from **1,433 IOPS at QD1** to about **1,527 at QD2**, then stayed near that rate through QD32. Its p99 climbed from **0.82 ms at QD1 to 21.89 ms at QD32**. The Cisco USB was already at essentially full sequential read speed at QD2. Moving to QD32 kept it near 426 MB/s and took sequential-read p99 from **0.68 to 10.03 ms**.

The P41's extra worker sweep held aggregate depth at 64. Medians ranged from **47.3k to 47.5k random-read IOPS** with 1–16 pinned workers. Raising depth again to 128 in the single-worker sweep reached **47.6k IOPS** with **6.65 ms p99**. The tested workload gained little from more workers or deeper queues.

### A small background writer can change the read experience

| Drive | 4 KiB QD1 read p99, alone | Read p99 with 15 MiB/s sequential writes | Read IOPS change |
| --- | ---: | ---: | ---: |
| SM951 | 0.100 ms | 0.110 ms | −3% |
| S4520 | 0.132 ms | 0.387 ms | −10% |
| P41 Plus | 0.187 ms | 0.313 ms | −24% |
| Cisco USB | 0.222 ms | 0.518 ms | −12% |
| Cisco SATA | 0.144 ms | 0.387 ms | −15% |
| Innodisk USB | 0.831 ms | 6.521 ms | −78% |

These are paired 60-second probes from the reviewer suite. The SM951 had the smallest tail-latency increase under this load. The S4520 led the flush workload and had a larger read-tail increase here. They answer different questions about the same drives.

### The full-drive extras show why the starting state matters

The S4520 averaged **72,826 IOPS** in the hour-long 4 KiB random 70/30 run and **55,335 IOPS** in its stable final ten minutes. The Cisco USB averaged **15,274 IOPS**, ending at a stable **13,251 IOPS**. The last window makes the S4520 about **4.2×** faster for that workload. Its separate pure random-write run finished at **84,046 IOPS** over the final ten minutes. In 128 KiB sequential 70/30, the SM951 averaged **1,416 MB/s** over its steady window and Cisco USB averaged **224 MB/s**. These extras were run on selected configurations.

The Cisco's **4.1×** SATA advantage in the write-saturation averages is a different comparison from the **3%** change in the matched flush test. The native SATA run successfully issued discard immediately before the saturation trace. The USB run started from prior use because its bridge exposed no discard. Connection, starting state, and test history all differ in that comparison. A native SATA run with discard deliberately omitted would help separate the connection effect from the benefit of starting with discarded LBAs.

## 5. Published specs, independent reviews, and wear

The table uses the matching capacity and form factor where published. Short peak tests, steady-state tests, and sustained traces have different starting conditions. The most useful comparisons match block size, queue depth, and preparation as closely as the records allow.

| Configuration | Published reference | How the HP results fit |
| --- | --- | --- |
| **SM951 256 GB AHCI** · Lenovo OEM `-000L1` | Tom's Hardware measured **2,150 MB/s** on its 256 GB RamCity sample and about **1,700 MB/s** on its separately identified **512 GB Lenovo OEM** sample. It also tested high-depth 128 KiB sequential 70% read. [Model and sequential comparison](https://www.tomshardware.com/reviews/samsung-sm951-ssd-128gb-256gb,4119-2.html) · [Mixed-workload review](https://www.tomshardware.com/reviews/samsung-sm951-ssd-128gb-256gb,4119-10.html) | Our **1,675 MB/s** short 1 MiB read peak is **22% below** the same-capacity retail sample and within **2%** of the Lenovo OEM result at a different capacity. That makes the OEM variant or platform a plausible explanation. Our **1,416 MB/s** steady 128 KiB 70/30 result corresponds to the review's workload, with exact preconditioning unmatched. |
| **S4520 480 GB M.2** | Intel's 480 GB **M.2** row gives **550/500 MB/s** sequential read/write at 128 KiB QD32 and **85k read, 48k write, 56k mixed 70/30 IOPS** at 4 KiB QD32. Intel used full-span testing after a sequential fill on CentOS with fio 3.5. [Intel product specification, Tables 3 and 7](https://www.stesz.com/Upload/SOLIDIGM/S4620/Intel-D3-S4520-S4620-datasheet.pdf#page=10) | Steady **549/507 MB/s** is within **1.4%** of the sequential ratings. The **87.4k** fixed-span reads are close to 85k, with the smaller span noted. The full-span **55.3k** final mixed-window IOPS is within **1.2%** of 56k, while the **72.8k** full-hour average shows why the window matters. The biggest mismatch is pure random write at **76.9k** for the hour and **84.0k** in its final ten minutes versus **48k** published. The available records establish the gap. They do not isolate the effects of firmware, prior state, host, and test timing. |
| **P41 Plus 512 GB** | Solidigm lists **3,500/1,625 MB/s** sequential read/write on PCIe 4.0 ×4 for 512 GB. The 1 TB and 2 TB ratings are higher. Tom's Hardware lists **115k/390k** 4 KiB random read/write for 512 GB and observed the **1 TB** sample drop from about **3,075 MB/s** to at most **250 MB/s** in its sequential write trace. [Solidigm product brief, p. 2](https://www.solidigm.com/content/dam/solidigm/en/site/products/client/d6/p41/documents/P41-Plus-Product-Brief.pdf#page=2) · [Capacity table](https://www.tomshardware.com/reviews/solidigm-p41-plus-ssd-review) · [Independent 1 TB trace](https://www.tomshardware.com/reviews/solidigm-p41-plus-ssd-review/2) | Short 1 MiB results of **3,125/1,350 MB/s** are **11%/17% below** the 512 GB ratings. The HP actually negotiated Gen3 ×4. Its 128 KiB single-worker sweep is a different workload from that peak test. Short random reads hit **92.8k IOPS** in the reviewer suite and **46.2k at QD32** in the later fixed-span sweep, illustrating substantial sensitivity to preparation and run state. The **~1,500 → 116–118 MB/s** write drop matches the review's two-stage shape. Its exact rate and drop point are from a smaller drive, a different testbed, and different preparation. |
| **Cisco 240 GB SATA** | Cisco's public catalog lists multiple 240 GB SATA M.2 options. The tested firmware ID `R9M2SH6Q240GQF73C` could not be matched to a published performance rating. [Cisco hardware specification](https://www.cisco.com/c/dam/en/us/products/collateral/servers-unified-computing/ucs-c-series-rack-servers/c240m6-lff-specsheet.pdf#page=52) | **429/165 MB/s** at steady 1 MiB is the native baseline. The S4520 is a separate SSD with its own capacity and spec. Published SATA signaling rates alone cannot predict this Cisco's media write speed. |
| **Cisco 240 GB USB** | Same physical unit as above. Native SATA is the strongest available reference for the USB path. | **428/165 MB/s** steady 1 MiB agrees closely with native SATA. The USB path fell behind at QD1 and hid discard. The lower USB random-write-saturation result combines the transport and the different preconditioning states. |
| **Innodisk USB Drive 3ME 64 GB** | An exact 64 GB manufacturer performance sheet or independent test could not be verified for the archived USB ID `196d:0201`. | **108/47 MB/s** steady sequential, **1.24 IOPS** sustained 4 KiB writes, and a **835 ms** median per-write flush describe this device on the HP. The 5 Gb/s negotiated link establishes the interface speed. It does not establish the drive's expected random-write rate. |

### Could wear explain the gaps?

| Drive | Evidence in the archived health logs | What it can explain |
| --- | --- | --- |
| **SM951** | About **14,933 power-on hours** before testing. SMART showed **2 reallocations** and **1 uncorrectable error**, unchanged in the final snapshot. The normalized wear-leveling attribute went from **58 to 55** during testing. | This is the clearest sign of prior use and wear in the batch. The normalized attribute is vendor-specific. The similar read result for Tom's Lenovo variant makes it difficult to assign the speed gap to wear. |
| **S4520** | **67 power-on hours** at the start. Reported endurance used, reallocated sectors, and uncorrectable errors were all **0** before and after the primary run. | The archived counters provide no evidence that wear drove its deviations from the spec. |
| **P41 Plus** | **0% → 1% used**, with **zero media/data-integrity errors** in both snapshots. Starting host writes were **3.17 TB**. | A link-generation difference and the write-cache transition have direct evidence. Media wear has little support as the explanation for the shortfall or timeout. |
| **Cisco, both paths** | The standardized ATA endurance and reported uncorrectable-error counters were **0** in the starting snapshots, with **0 reallocated sectors**. | The same unit delivered faster QD1 reads on SATA. Its paired connection tests and separate discard behavior provide stronger evidence than wear for the observed differences. |
| **Innodisk** | `smartctl` could not read endurance or media-health data through the USB device. | Wear remains unknown. Small writes were slow in both the flush and saturation workloads. A second sample would be needed to assess variation between devices. |

## Data and reproducibility

The repository contains the [comparison CSV](../results/2026/2026-12-hp-comparison/summary.csv), [one-second sequential-write traces](../results/2026/2026-12-hp-comparison/sequential-write-traces.csv), and a [provenance manifest](../results/2026/2026-12-hp-comparison/manifest.json). The manifest records both local backup checksums and identifies the relevant raw files within the Dec 19 HP archive.

For the read table, use `qd-summary.json` and take the highest median across QD1–32. The P41 worker comparison uses its standalone sweep's `results.csv`. For PTS throughput, use `pts-tp-*-steady.json` and average the last five values only when `steady` is true. For the write-and-flush table, use `jobs[0].write.iops` and `jobs[0].sync.lat_ns.percentile` in the raw fio result. The sequential trace uses the one-second `io_bw.1.log` samples, converted from KiB/s to MB/s. The report uses completed runs and successful retries. Partial and failed jobs are noted where they affect coverage.
