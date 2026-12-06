# Kết quả Benchmark chính thức 1/2/4/8 CPU & Phân tích bộ nhớ Slab — Issue #65 (W07 B03/B04)

Refs #63, #65.

## Đối chiếu tiêu chí đầu ra Issue #65
- [x] Đo `KALLOC_BASELINE=1` (`baseline`) và `=0` (`percpu`) trên cùng SHA đo `60e168d860209ec6b4555f48c529b89c85bcb996`, đủ 1/2/4/8 CPU (`8/8` ô PASS), `make clean` giữa mọi ô, ghi rõ `workers_cfg` và `workers_obs` (`obs_mask`), 1 warm-up + 3 lượt page hợp lệ + 5 vòng object sau warm-up.
- [x] Giữ đủ 8 raw log, CSV toàn bộ (`*_all.csv`), CSV hợp lệ (`*_pass.csv`) và `manifest.json` ghi SHA đầy đủ, `git_dirty` (`True`), `measured_source_clean` (`True`), môi trường/CPU máy chủ, QEMU/GCC, lệnh, RAM 128 MB, worker, timeout, đơn vị, workload, kiểm tra `ops` và phân loại lỗi (`BUILD_FAIL`/`TIMEOUT`/`PANIC`/`ASSERTION_FAIL`/`MISSING_RUNS`).
- [x] Xuất bảng & 2 biểu đồ throughput trang (`baseline` vs `percpu`, 1/2/4/8 CPU) kèm median, min–max, biên độ, số lượt hợp lệ, speedup từng CPU, giải thích bằng counter `local_hit/miss/steal` và giới hạn phép đo.
- [x] Xuất bảng & biểu đồ bộ nhớ 4 class (`64/128/256/1280 B`): payload yêu cầu, stride/rounding, metadata/tail padding, free slots, trang rỗng giữ lại sau tải (`retained_B`), đối chiếu `live` trước/đỉnh/sau qua 5 vòng và kiểm tra dấu hiệu tăng `live` / `slab_pages`.

## 1. Metadata, SHA đo và môi trường

| Hạng mục | Giá trị |
|---|---|
| Thời điểm đo | `2026-12-06T10:56:27.950253+07:00` |
| Git SHA đầy đủ (`HEAD`) | `60e168d860209ec6b4555f48c529b89c85bcb996` |
| `git_dirty` / `measured_source_clean` | `True` / `True` |
| OS / Kernel host | `Linux minhlth 7.2.7 #3 SMP PREEMPT_DYNAMIC Tue Sep 22 20:19:06 +07 2026 x86_64 GNU/Linux` |
| CPU / RAM host | `Intel(R) Core(TM) i7-9850H CPU @ 2.60GHz` (6C/12T) · `14.76 GiB` |
| Toolchain / QEMU | `riscv64-unknown-elf-gcc (14.2.0+19) 14.2.0` · `QEMU emulator version 10.2.1 (Debian 1:10.2.1+ds-1ubuntu3.3)` |
| Guest RAM / Timeout | `128 MB` / `120.0 s` |
| Đơn vị & định nghĩa op | `riscv time CSR ticks (10 MHz on QEMU virt)` · `1 page op = 1 kalloc() + kfree() pair` |
| Trạng thái ma trận | `8/8` ô PASS · ô thiếu/lỗi: `0` |

> **Lưu ý `git_dirty`**: `git_dirty=true` do file chưa commit (`M scripts/run_alloc_bench.py`). `measured_source_clean=True` xác nhận `kernel/`, `user/`, `mkfs/`, `Makefile` sạch 100% khớp commit `60e168d860209ec6b4555f48c529b89c85bcb996`. Commit `scripts/run_alloc_bench.py` trước rồi chạy lại `python3 scripts/run_alloc_bench.py` sẽ cho `git_dirty=false`.

### Kiểm tra worker cấu hình / quan sát và số op từng ô

| Backend | CPUS | `workers_cfg` | `workers_obs` (`obs_mask`) | Ops/lượt | Page PASS | Obj PASS | Trạng thái | Raw log |
|---|---:|---:|---|---:|---:|---:|---|---|
| `baseline` | 1 | 1 | 1 (`0x1`) | 8 000 | 3/3 | 20/20 | **PASS** (`OK`) | [raw_baseline_cpus1.log](raw_baseline_cpus1.log) |
| `baseline` | 2 | 2 | 2 (`0x3`) | 16 000 | 3/3 | 20/20 | **PASS** (`OK`) | [raw_baseline_cpus2.log](raw_baseline_cpus2.log) |
| `baseline` | 4 | 4 | 4 (`0xf`) | 32 000 | 3/3 | 20/20 | **PASS** (`OK`) | [raw_baseline_cpus4.log](raw_baseline_cpus4.log) |
| `baseline` | 8 | 8 | 8 (`0xff`) | 64 000 | 3/3 | 20/20 | **PASS** (`OK`) | [raw_baseline_cpus8.log](raw_baseline_cpus8.log) |
| `percpu` | 1 | 1 | 1 (`0x1`) | 8 000 | 3/3 | 20/20 | **PASS** (`OK`) | [raw_percpu_cpus1.log](raw_percpu_cpus1.log) |
| `percpu` | 2 | 2 | 2 (`0x3`) | 16 000 | 3/3 | 20/20 | **PASS** (`OK`) | [raw_percpu_cpus2.log](raw_percpu_cpus2.log) |
| `percpu` | 4 | 4 | 4 (`0xf`) | 32 000 | 3/3 | 20/20 | **PASS** (`OK`) | [raw_percpu_cpus4.log](raw_percpu_cpus4.log) |
| `percpu` | 8 | 8 | 8 (`0xff`) | 64 000 | 3/3 | 20/20 | **PASS** (`OK`) | [raw_percpu_cpus8.log](raw_percpu_cpus8.log) |

## 2. Throughput tầng trang — 1 / 2 / 4 / 8 CPU (B03)

Workload `page_batch_af`: `batch=32` trang, `iters=250`/worker (`8 000` op/worker/lượt), 1 warm-up + 3 lượt đo hợp lệ. Mọi lượt đạt `err=0`, `alloc_ok == ops`, `alloc_fail=0`, `free_before == free_after`.

| CPUS | Backend | Lượt hợp lệ | Median (ops/s) | Min–Max (ops/s) | Biên độ (`%`) | Mean (ops/s) | Speedup (`percpu/base`) |
|---:|---|---:|---:|---:|---:|---:|---:|
| 1 | `baseline` | 3/3 | **66 510.75** | 64 179.86 – 67 213.05 | 3 033.19 (4.56%) | 65 967.89 | 1.000× (mốc) |
| 1 | `percpu` | 3/3 | **64 220.40** | 63 854.72 – 65 095.43 | 1 240.71 (1.93%) | 64 390.18 | **0.966× (-3.44%)** |
| 2 | `baseline` | 3/3 | **127 730.13** | 121 208.45 – 129 134.73 | 7 926.28 (6.21%) | 126 024.44 | 1.000× (mốc) |
| 2 | `percpu` | 3/3 | **122 014.46** | 121 431.25 – 122 393.50 | 962.25 (0.79%) | 121 946.40 | **0.955× (-4.47%)** |
| 4 | `baseline` | 3/3 | **233 186.69** | 226 613.81 – 233 812.84 | 7 199.03 (3.09%) | 231 204.45 | 1.000× (mốc) |
| 4 | `percpu` | 3/3 | **223 054.96** | 210 134.11 – 227 661.11 | 17 527.00 (7.86%) | 220 283.39 | **0.957× (-4.34%)** |
| 8 | `baseline` | 3/3 | **254 658.56** | 252 624.93 – 255 188.30 | 2 563.37 (1.01%) | 254 157.26 | 1.000× (mốc) |
| 8 | `percpu` | 3/3 | **247 621.29** | 246 028.56 – 249 017.55 | 2 988.99 (1.21%) | 247 555.80 | **0.972× (-2.76%)** |

![Page Throughput by CPU](charts/page_throughput_by_cpu.png)

![Multi-CPU Scaling and Speedup](charts/page_speedup_scaling.png)

### Bộ đếm `local_hit / local_miss / steal` (Warm-up vs 3 lượt đo)

| CPUS | Backend | Warm-up `hit` | Warm-up `miss` | Warm-up `steal (att/succ)` | 3 lượt đo `hit` | 3 lượt đo `miss` | 3 lượt đo `steal (att/succ)` |
|---:|---|---:|---:|---:|---:|---:|---:|
| 1 | `baseline` | 0 | 0 | 0 / 0 | 0 | 0 | 0 / 0 |
| 1 | `percpu` | 8 000 | 0 | 0 / 0 | 24 000 | 0 | 0 / 0 |
| 2 | `baseline` | 0 | 0 | 0 / 0 | 0 | 0 | 0 / 0 |
| 2 | `percpu` | 15 968 | 32 | 32 / 32 | 48 000 | 0 | 0 / 0 |
| 4 | `baseline` | 0 | 0 | 0 / 0 | 0 | 0 | 0 / 0 |
| 4 | `percpu` | 31 904 | 96 | 96 / 96 | 96 000 | 0 | 0 / 0 |
| 8 | `baseline` | 0 | 0 | 0 / 0 | 0 | 0 | 0 / 0 |
| 8 | `percpu` | 63 776 | 224 | 224 / 224 | 192 000 | 0 | 0 / 0 |

**Giải thích & giới hạn phép đo:**
- **Warm-up**: `kinit()` chạy trên hart 0 nên toàn bộ trang ban đầu nằm ở `kmem[0]`. Mỗi hart phụ (`1..N-1`) mượn đúng `32` trang (`AB_PAGE_BATCH`) ở lô đầu tiên => `local_miss = steal_attempts = steal_success = (N - 1) × 32` (`0 / 32 / 96 / 224` ứng với `1 / 2 / 4 / 8 CPU`). Khi `kfree()`, trang quay về `kmem[id]` cục bộ của từng hart.
- **Sau warm-up (3 lượt đo)**: `percpu` đạt **100% `local_hit`** (`0` miss, `0` steal). `baseline` chỉ dùng 1 khóa toàn cục nên `local_hit/miss/steal = 0`.
- **Vì sao speedup gần `~1.0×` trên QEMU TCG**: cả hai backend đều chạy `memset` 4 KiB trong `kfree()` + `memset` 4 KiB trong `kalloc()` (**8 KiB/op ngoài vùng khóa**), trong khi đoạn găng trong khóa chỉ ~3 lệnh pop/push freelist; `percpu` lại thêm `push_off()/cpuid()/pop_off()` và 2 atomic counter (`local_hit`, `alloc_ok`). Trên QEMU TCG (mô phỏng phần mềm, không có tranh chấp cache-line phần cứng thực), chi phí `memset` áp đảo contention khóa. Ở `CPUS=8` trên host 6 nhân vật lý / 12 luồng, lập lịch host cũng gây dao động giữa các lượt.
- **Giới hạn**: QEMU TCG không phản ánh độ trễ contention silicon RISC-V thực; workload `page_batch_af` đối xứng (cấp và trả trên cùng hart) nên không tạo cross-CPU producer–consumer stealing sau warm-up; số lượt đo mỗi ô là `n=3` nên báo cáo cả median lẫn khoảng min–max.

## 3. Phân tích bộ nhớ Slab theo 4 size class (B04)

Workload `obj_4class_5r` (1 warm-up + 5 vòng đo, header `32 B`/trang 4 096 B, policy hiện tại **giữ trang rỗng, chưa reclaim**):

| Class (B) | Cap/slab | Req (B) | Test objs | Req payload (B) | Stride (B) | Rounding (B / %) | Slab pages (B) | Meta (B) | Tail pad (B) | Free slots (đỉnh / sau) | Empty sau tải | Retained (B) |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **64** | 63 | 40 | 70 | 2 800 | 4 480 | 1 680 (37.5%) | 2 (8 192) | 64 | 64 | 56 / 126 (cap 126) | 2 | 8 192 |
| **128** | 31 | 100 | 35 | 3 500 | 4 480 | 980 (21.9%) | 3 (12 288) | 96 | 288 | 58 / 93 (cap 93) | 3 | 12 288 |
| **256** | 15 | 136 | 18 | 2 448 | 4 608 | 2 160 (46.9%) | 2 (8 192) | 64 | 448 | 11 / 29 (cap 30) | 1 | 4 096 |
| **1280** | 3 | 1112 | 5 | 5 560 | 6 400 | 840 (13.1%) | 3 (12 288) | 96 | 672 | 4 / 9 (cap 9) | 3 | 12 288 |
| **Tổng** | — | — | — | **14 308** | **19 968** | **5 660 (28.3%)** | **10 (40 960)** | **320** | **1 472** | — | **9** | **36 864** |

![Slab Memory Breakdown](charts/slab_memory_breakdown.png)

### Đối chiếu `live` trước / đỉnh / sau và độ ổn định qua 5 vòng

| Class (B) | `base_live` | `peak_live` | `after_live` | `slab_pages` (r1→r5) | `empty_slabs` (r1→r5) | `retained_B` (r1→r5) | Bản ghi PASS | Tăng `live` | Tăng `slab_pages` |
|---:|---:|---:|---:|---|---|---|---:|---|---|
| **64** | 0 | 70 | 0 | 2 | 2 | 8 192 | 40/40 | **Không** | **Không** |
| **128** | 0 | 35 | 0 | 3 | 3 | 12 288 | 40/40 | **Không** | **Không** |
| **256** | 1 | 19 | 1 | 2 | 1 | 4 096 | 40/40 | **Không** | **Không** |
| **1280** | 0 | 5 | 0 | 3 | 3 | 12 288 | 40/40 | **Không** | **Không** |

### Đối chiếu 3 mốc `slab_dump` (`raw_percpu_cpus8.log`)

| Mốc | Class | Slabs | Empty | Live | Free | `page_B` | `meta_B` | `tail_B` | `retained_B` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `w06_clients_active` | c64 | 2 | 1 | 1 | 125 | 8 192 | 64 | 64 | 4 096 |
| `w06_clients_active` | c128 | 3 | 3 | 0 | 93 | 12 288 | 96 | 288 | 12 288 |
| `w06_clients_active` | c256 | 2 | 1 | 1 | 29 | 8 192 | 64 | 448 | 4 096 |
| `w06_clients_active` | c1280 | 3 | 3 | 0 | 9 | 12 288 | 96 | 672 | 12 288 |
| `w06_obj_baseline` | c64 | 2 | 2 | 0 | 126 | 8 192 | 64 | 64 | 8 192 |
| `w06_obj_baseline` | c128 | 3 | 3 | 0 | 93 | 12 288 | 96 | 288 | 12 288 |
| `w06_obj_baseline` | c256 | 2 | 1 | 1 | 29 | 8 192 | 64 | 448 | 4 096 |
| `w06_obj_baseline` | c1280 | 3 | 3 | 0 | 9 | 12 288 | 96 | 672 | 12 288 |
| `w06_obj_final` | c64 | 2 | 2 | 0 | 126 | 8 192 | 64 | 64 | 8 192 |
| `w06_obj_final` | c128 | 3 | 3 | 0 | 93 | 12 288 | 96 | 288 | 12 288 |
| `w06_obj_final` | c256 | 2 | 1 | 1 | 29 | 8 192 | 64 | 448 | 4 096 |
| `w06_obj_final` | c1280 | 3 | 3 | 0 | 9 | 12 288 | 96 | 672 | 12 288 |

**Nhận xét bộ nhớ:**
- Bảo toàn byte khớp tuyệt đối ở cả 4 class: `meta_B + tail_pad_B + (base_live × class_size) + req_payload_B + rounding_B + (free_slots_peak × class_size) == slab_pages × 4 096 B`.
- Rounding lớn nhất ở `c256` (`136 → 256 B`, `46.9%`) và `c64` (`40 → 64 B`, `37.5%`); thấp nhất ở `c1280` (`1 112 → 1 280 B`, `13.1%`). Metadata chiếm `320 B` (`0.78%` của 40 KiB), tail padding chiếm `1 472 B` (`3.59%`).
- `c256` có `base_live = after_live = 1` do `userinit()` giữ root inode `/` cấp phát động từ PR #62 (`1` trang đang dùng + `1` trang rỗng = `4 096 B` retained). Mốc `w06_clients_active` có thêm 1 `struct file` sống ở `c64` rồi trả về `0` sau `fileclose()`.
- **Retained theo policy vs rò rỉ**: 9/10 trang rỗng (`36 864 B`) được giữ lại làm cache theo policy no-reclaim hiện tại. **Không có dấu hiệu `live` tăng hay `slab_pages` tiếp tục tăng** qua toàn bộ `40/40` bản ghi/class (`160` bản ghi PASS).

## 4. Bộ dữ liệu & hướng dẫn chạy lại cho Linh và Khánh

- Runner: `scripts/run_alloc_bench.py`
- Raw logs: `results/w07/raw_{baseline,percpu}_cpus{1,2,4,8}.log`
- CSV & manifest: `results/w07/{page,obj}_bench_{all,pass}.csv`, `results/w07/manifest.json`
- Biểu đồ: `results/w07/charts/{page_throughput_by_cpu,page_speedup_scaling,slab_memory_breakdown}.png`

```bash
# Chạy đủ ma trận 2 backend x 4 mức CPU (1/2/4/8), xuất raw log, CSV và manifest.json vào results/w07/
python3 scripts/run_alloc_bench.py

# Hoặc chạy sang thư mục riêng để đối chiếu độc lập (không ghi đè results/w07/)
python3 scripts/run_alloc_bench.py --out-dir results/w07/repro_check --timeout 120
```

**Kiểm tra CI/CD cục bộ khớp `.github/workflows/test.yml`:**
```bash
make fmt && git diff --exit-code
make clean && make kernel/kernel fs.img
./test-xv6.py usertests
./test-xv6.py crash
```
