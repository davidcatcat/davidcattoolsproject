# Lessons Learned — CI 事故與技術決策

日期：**2026-10-11**。案例：[Issue #99](https://github.com/davidcatcat/davidcattoolsproject/issues/99)／[PR #100](https://github.com/davidcatcat/davidcattoolsproject/pull/100)。

這份記錄區分「當時想法」與「最後實證」。不要把探索性方案寫成已上線或已節費。

## L01 — 先驗證是否重複觸發，再調整 Trigger

- **症狀：** llmtool feature branch 每次 Push 及 PR 更新，都可能各觸發一套 Python CI。
- **證據：** Issue #99 的 14 天歷史分析發現 99 個 SHA 同時有 Push + PR（估計約 300 Linux-equivalent 分鐘重複）；樣本和計費價格有限制。
- **處理：** PR #100 將產品 CI 改成 `push: main` + `pull_request`，保留手動 `workflow_dispatch`。
- **驗收：** PR 最終候選 `0adbc2c...` 有正常 PR run，沒有同 SHA feature Push 重複 run；Merge 後 main Push run 仍成功。
- **教訓：** 省掉的是**重複觸發**，不是刪除必要測試。沒有 PR 的 feature SHA 需要 Draft PR 或明確的手動驗證；不能自行繼承舊 SHA 綠燈。

## L02 — 單 Job 比雙 Job 短，不等於成本更低

- **當時假設：** 將 Python 3.9 和 3.14 兩個 Matrix Job 串成單 Job，利用每 Job 向上取整可能省分鐘。
- **實驗結果：** 舊 Matrix 約 5 模型分鐘／Run；單 Job 約 6，且 Wall time 約 319 秒而非 165 秒。實驗期間觀察到 `LD_LIBRARY_PATH` 跨階段保留了先前 Python 的路徑，不能聲稱完整 VM 隔離。
- **決策：** Codex 獨立審查 `CHANGES_REQUIRED`，Claude 接受證據後恢復雙 Job Matrix；最終樣本亦約 5 分鐘。
- **教訓：** 用真實 Job duration 比較，別把短任務（例如 ai-loop 的十幾秒 Job）的節費模型直接套到長測試。計費是模型估算，非發票。

## L03 — 必須知道 GitHub CI 究竟測了哪個 SHA

- **症狀：** PR event 的 Merge Ref 和 source Head 不同；只看綠燈可能讓錯誤版本被視為原始碼證據。
- **處理：** 顯式 Checkout PR head SHA，檢查實際 Git HEAD；要求 event-time base 為 Head 祖先，否則 Fail。
- **驗收：** 新版 PR CI 的兩個 Job 分別列印並證明 `0adbc2c...`，Base `7c6f955...` 已包含。合併前 Coordinator 另外查 live main 並用 expected Head guard。
- **教訓：** SHA 之外，還要檢查**事件時 Base**和**合併當下 Base**。只用 main Merge 後 CI 無法提前阻擋錯誤整合。

## L04 — 故障注入不能污染待合併的正式 SHA

- **事件：** 舊候選 `1caa366...` 正常 PR run 成功，卻又在相同 SHA 用 `workflow_dispatch` 注入 Python 3.9 故意 FAIL。
- **影響：** `ai_loop.wait_ci` 看到同 SHA 成功與失敗，正確回報 `CIFailure`。這不是控制器錯誤。
- **處理：** 從正式 Workflow 移除常駐 `inject_failure`，保留舊紅 run 作為實驗證據。修復後形成新 HEAD `0adbc2c...`，重新完成 PR CI 和獨立 Review。
- **教訓：** 故障注入使用**非 Release 候選**和單獨的證據；不能刪除、忽略或用大量重跑把真正失敗的紀錄擠掉。

## L05 — Linux Test PASS 不是 Native Mac PASS

- **證據：** PR #100 的 Linux 3.9／3.14 各 `1,391 tests OK (skipped=27)`；獨立 Codex 報告將 skips 分為 26 個 native Mac required，1 個 case-alias filesystem。
- **決策：** 保留原有安全 verifier `12/12`、完整 Python 測試、其他平台與適用 Mac gate；不以節費名義繞過。
- **教訓：** 明確記錄每個平台的 `PASS / PENDING / NOT-TESTED`；沒有跑過的測試不能補寫成 PASS。

## L06 — 模組在時間上限結束且沒有最終行，先找原因

- **症狀：** exact-head 的遠端測試在每模組 180 秒的上限結束了一個測試模組；模組沒有最終行、計數為零個測試，有些 head 的 run 第二次重試通過（[Issue #4286](https://github.com/davidcatcat/davidcattoolsproject/issues/4286)、[Issue #4275](https://github.com/davidcatcat/davidcattoolsproject/issues/4275)）。
- **證據：** 一開始被讀成測試 hang 住，但讀碼在模組裡找不到沒有終點的等待。原因是前一個晚上合併的改動（[Issue #4120](https://github.com/davidcatcat/davidcattoolsproject/issues/4120)）：每次建立 status index 都會透過解析套件原始碼重算 status index 的 fingerprint，而該模組要建立約五十個；模組從數秒變成約到上限。
- **處理：** 2026-12-15 合併兩個修復：[PR #4287](https://github.com/davidcatcat/davidcattoolsproject/pull/4287) 讓 fingerprint 每個程序只算一次（[Issue #4286](https://github.com/davidcatcat/davidcattoolsproject/issues/4286)）；[PR #4281](https://github.com/davidcatcat/davidcattoolsproject/pull/4281) 移除每模組上限，讓 run 只受其 session 限制，且被停下的 run 會指出進行中的模組與測試（[Issue #4275](https://github.com/davidcatcat/davidcattoolsproject/issues/4275)）；遵循 Owner 的指示：時間上限不是 hang 的答案，要找原因。
- **驗收：** 一個 head 不含第一個修復的 pull request，在該修復上 main 後仍然慢，因為測試執行的是受測 head 的程式碼，而上限屬於 main 上的 runner 程式碼；上限移除後才通過（[PR #4284](https://github.com/davidcatcat/davidcattoolsproject/pull/4284)）。
- **教訓：** 模組在時間上限結束、沒有最終行時，不要先讀成測試 hang 住；要查模組程式碼裡有沒有沒有終點的等待，並找出原因在 runner 程式碼還是受測程式碼。時間上限不是 hang 的答案，原因要找到。

## L07 — 沒有 Git 衝突不代表可以不同步 main 就合併

- **症狀：** 按 M1（見 [Issue #1317](https://github.com/davidcatcat/davidcattoolsproject/issues/1317)），只要沒有 Git 衝突，merge 就不需要先把 main 同步上去。因此兩個各自都通過 exact-head 檢查、但誰都沒改到對方檔案的 pull request，合併之後仍然可能一起把 main 弄紅：main 的 CI 跑在兩個改動合併後的位置，而每一個 pull request 的 exact-head 檢查都只看得到「該 head 加上它自己的 base」，那個位置在合併之前並不存在，從沒被跑過。
- **證據：** 2026-12-19 有兩件。第一件：[PR #4569](https://github.com/davidcatcat/davidcattoolsproject/pull/4569)（data directories 的 setup step，`tools/llmtool/llmtool/setup_data_dirs.py` 的 `plan_data_directories`、`apply_data_directories_plan`）與 [PR #4568](https://github.com/davidcatcat/davidcattoolsproject/pull/4568)（中斷回復測試 `tools/llmtool/tests/test_setup_interrupt_recovery_3094.py` 的 `APPLIED_LINES`）各自都通過 exact-head 檢查、且沒有 Git 衝突，但兩個都合併之後，main 上的 `test_setup_interrupt_recovery_3094` 失敗：測試預期每一行都是 `step=... result=applied`，而 plan 現在會多產出 data directories 這一 step，輸出多了一行 `step=data_directories result=applied`，測試沒改。第二件：同一天，[PR #4581](https://github.com/davidcatcat/davidcattoolsproject/pull/4581) 新增了 installed-tree freshness gate 的測試（`tools/llmtool/tests/test_source_freshness_installed_3094.py` 的 `InstalledFreshnessTests`，其中 `test_source_checkout_without_metadata_is_checked_as_on_main` 用 build 與 manifest step 蓋出一棵 packed tree，並假設 source checkout 裡沒有 `install-metadata.json`），而 [PR #4579](https://github.com/davidcatcat/davidcattoolsproject/pull/4579) 讓 manifest step（`tools/llmtool/npm/pack_manifest.py` 的 `write_manifest`）也寫入 `install-metadata.json`；兩個都合併之後，source checkout 的 case 在該處發現了 metadata，改走 installed 分支而失敗（`tools/llmtool/llmtool/source_freshness.py` 的 `require_fresh_source`），而這個失敗落在 PR #4581 沒有觸碰的模組上。
- **處理：** 第一件：[PR #4572](https://github.com/davidcatcat/davidcattoolsproject/pull/4572) 把 data directories 那一行補進 `APPLIED_LINES`；當時在等待中的兩個 pull request 先扣住，等它合併後再更新重跑，沒有花任何 repair。第二件：一個只選了 `test_source_freshness_installed_3094.py` 那個模組的 pull request 在 scope 之外失敗，它的 repair 也動不到 `test_installed_tree_end_to_end_3094.py` 那個檔案；最後由 [PR #4586](https://github.com/davidcatcat/davidcattoolsproject/pull/4586) 修 main，把 end-to-end case（`tools/llmtool/tests/test_installed_tree_end_to_end_3094.py` 的 `InstalledTreeEndToEndTests`）加進該件的範圍，並加上限制，只讓它的 setup 改動，讓 source checkout 的 case 回過頭去。
- **教訓：** 當失敗落在這個 pull request 沒有觸碰的模組時，先查 main 本身在該模組是不是紅的、是哪兩個合併進去的 pull request 在這裡相遇；把受影響的 pull request 扣住，不要在它們上面花任何 repair；用一個小件修好 main；然後再更新被扣住的 pull request。

## L08 — 測試隔離使用者檔案，設定的變數不夠會漏在 CI 上爆

- **症狀：** [PR #4621](https://github.com/davidcatcat/davidcattoolsproject/pull/4621)（[Issue #2793](https://github.com/davidcatcat/davidcattoolsproject/issues/2793)）本身沒有問題，但三個測試模組在 GitHub 的 hosted ubuntu runner 上失敗，約 23 個 error，例如 `CONFIG_PROVIDER_NOT_READY`（`tools/llmtool/llmtool/diagnostics.py` 的 `CONFIG_PROVIDER_NOT_READY`）；同樣的程式碼在本地是過的。
- **證據：** PR #4621 讓 config 模組改用 `tools/llmtool/llmtool/user_config_paths.py` 的 `user_config_dir` 解析使用者 config 目錄，而它會先讀 `XDG_CONFIG_HOME`、讀不到才回落到 `~/.config`。`tools/llmtool/tests/test_chat_tui.py`、`tools/llmtool/tests/test_chat_tui_pm_management.py` 和 `tools/llmtool/tests/test_ask_signal_unraisable.py` 建立臨時 home 的方式只設了 `HOME`，並在該 home 底下寫出 `config.yaml`；GitHub 的 hosted ubuntu runner 預設已設定 `XDG_CONFIG_HOME`，於是用者 config 解析改指向 runner 的位置、找不到該 home 底下的 `config.yaml`，config 沒有 ready，上述三個模組因此在 runner 上報錯。
- **處理：** 跟進在 Issue #2793：這三個測試的 setup 在設 `HOME` 之外也清除 `XDG_CONFIG_HOME`，讓解析回到臨時 home；測試的 assertions 全部維持不變。
- **教訓：** 要隔離使用者檔案的測試，必須把 resolver 會讀的每一個變數都控制起來，不能只設 `HOME`；一個改動了這類 resolver 的 package，要列出來所有名稱（names）該變數的測試。

## L09 — CI 的 Python 比宣告下限新，下限版本才驗得到載入失敗

- **症狀：** package 在 `tools/llmtool/pyproject.toml` 宣告 `requires-python >=3.9`；2026-12-19 在一台全新的 Linux arm64 機器、用系統 Python 3.9.25 的 clean-machine run 跑到 `llmtool --help` 就失敗。
- **證據：** 原因是三個模組用了 `X | None` 的註解寫法（`tools/llmtool/llmtool/direct_reassignment.py` 的 `Reassignment`、`tools/llmtool/llmtool/project_active_selection.py` 的 `ProjectTrustConfig`、`tools/llmtool/llmtool/project_provider_allowance.py` 的 `ProviderDecision`），而 Python 3.9 在載入模組時就拒絕這種寫法，它要 3.10 才認得；CI 只跑 Python 3.13 和 3.14（`check (macOS 3.13)`、`check (Linux 3.14)`），所以從沒見過這個問題。
- **處理：** 跟進在 [Issue #3094](https://github.com/davidcatcat/davidcattoolsproject/issues/3094)、[PR #4627](https://github.com/davidcatcat/davidcattoolsproject/pull/4627)（2026-12-19 合併）：這三個模組現在能在 3.9 上載入；加上一個靜態測試（`tools/llmtool/tests/test_python39_import_floor_3094.py` 的 `python39_problems`／`test_package_files_load_on_python39`）遍歷整個 package、對任何 3.10 才有的寫法直接失敗；之後在 3.9 上再做一次全新的 clean-machine run，`llmtool --help` 與 `--version` 都通過。
- **教訓：** 當 CI 的 Python 比宣告的下限新，唯一可靠的防線是一項靜態檢查，或是在下限版本上真的跑一次；CI 的綠燈只證明 CI 那個版本能載入，不代表宣告的下限能載入。

## L10 — CI 會在第一個失敗就停下時，一次紅 run 看不到完整清單

- **症狀：** 2026-12-19，[PR #4621](https://github.com/davidcatcat/davidcattoolsproject/pull/4621) 與 [PR #4623](https://github.com/davidcatcat/davidcattoolsproject/pull/4623) 各需要連續好幾輪 spec 修正；每一輪 Linux CI run 都出現新的失敗測試模組、一次最多三個，完整清單一直拿不到。
- **證據：** 原因是 Linux CI workflow 的 Offline test shard step 以 bash 加 `-e` 在迴圈裡逐個執行模組，三個 shard 都在碰到第一個失敗的模組時就停止，其後的模組根本沒有被執行，所以每輪 CI 只「揭露」各 shard 的第一個失敗、最多三個。第一次想取得完整清單的嘗試，把兩個 pull request 的全部模組在同一台機器上同時執行，兩組 run 互相干擾，失敗既會多出、也會被遮住。
- **處理：** 改為把每個模組一次只跑一個、從不並行，先在各 pull request 的 head 上全部跑過，再把每個失敗模組放到 merge base 上重跑，只保留在 head 失敗、在 base 通過的模組；`scripts/` 底下的測試也一併納入，因為 shard 也會執行它們。Owner 另准了一項變更（[Issue #4631](https://github.com/davidcatcat/davidcattoolsproject/issues/4631)），讓 shard 跑完所有模組、把全部失敗留到最後一併回報。
- **教訓：** 當一個 CI job 可能在第一個失敗就停止，一次紅 run 不等於完整清單；寫任何修正之前，先以逐模組的串列 run 對 merge base 取得完整清單；同一台機器上絕不同時跑兩趟這樣的排查。

## L11 — Mac check 顯示 cancelled 不一定是 capacity cancel：同一 PR 的任何 label 或 push 都會取消進行中的 run

- **症狀：** 2026-12-16，某一個 pull request 的 Mac CI run 顯示為 cancelled，當時第一時間被讀成 runner capacity cancel。
- **證據：** main 上的 Mac CI workflow（`.github/workflows/llmtool-mac-ci.yml`）在 pull request 的 `opened`、`synchronize`、`reopened`、`labeled` 事件啟動，它的 concurrency group 是 workflow 加上 pull request 的 ref，`cancel-in-progress` 對除手動 dispatch（`workflow_dispatch`）外的所有事件生效；`select` job 只在 `labeled` 事件、且加的 label 是 `mac-ci` 或 `mac-ci-intel` 時才執行。因此，在一個 pull request 的 Mac run 進行中加任何 label、或向它 push，都會取消那個進行中的 run；若加的 label 不是 `mac-ci`／`mac-ci-intel`，新 run 的 jobs 全部被跳過（`select` job 不通過），pull request 就只剩一個 cancelled 的 Mac check、沒有新的 run 在跑；移除 label 則什麼都不啟動。
- **處理：** 在一個 pull request 的 Mac run 進行中，不加 label、不向它 push；當 Mac check 顯示 cancelled，先查該 pull request 在那個時間點的 label 與 push 事件，再判斷是不是 capacity cancel；用正常的 advance step 重新啟動一個新的 Mac run。
- **教訓：** cancelled 的 Mac check 不能直接讀成 capacity cancel；同一 pull request 自己的 label 變更或 push 就會取消進行中的 run，而加的 label 若不是 Mac 觸發的 label，取消之後也不會跟著新的 run；先核對該 pull request 當時的事件，再判斷取消原因。

## L12 — Mac run 結束為 failed、job 都被取消且沒有 runner 也沒有 step：macos-15 沒有可用 runner，不是 code 的問題

- **症狀：** 2026-12-23，pull request 4945 的 Mac run 51287347120 結束為 failed，它的兩個 job 都被取消；沒有加任何 label，開始之後也沒有任何 push。
- **證據：** 兩個 job 都要求 machine type `macos-15`；`select` job 從 08:31:30 等到 08:50:18 UTC，`check (macOS 3.13)` job 從 08:50:19 等到 09:44:36 UTC；兩個 job 都沒有 runner 名稱、也沒有任何一個 step，GitHub 在兩個 job 上的訊息都是 `The job was not acquired by Runner of type hosted even after multiple attempts.`；同一小時內，要求 `macos-15-intel` 的其他 pull request 的 jobs 都取得了 runner。
- **處理：** 先查看該 run 的 jobs；當 job 沒有 runner、沒有 step、且帶這條訊息時，表示沒有任何測試跑過，code 沒有需要修的東西；若其他都沒有改動，就把同一個 run 重新啟動。
- **教訓：** 沒有 runner、沒有 step 的 cancelled Mac check 對 code 什麼都說不了；它不是 pass、也不是失敗的測試；靠這條訊息和該 pull request 的事件，把它與 L11 的情況區分開來。

## 已完成與待追蹤

- **DONE：** Claude 修復、Codex 對新 HEAD 獨立 Review `APPROVE`、PR #100 合併 main `2cd337e...`，新 [main CI](https://github.com/davidcatcat/davidcattoolsproject/actions/runs/38082328745) `SUCCESS`。
- **PENDING：** 按至少七天、同口徑的 Billing 和 Runs/Jobs/OS 資料衡量實際節費；節費百分比目前只可稱 `ESTIMATE`。
- **另案：** ai-loop helper CI 的短 Job／控制分支路徑對稱，遵循獨立控制器發行與 Mac 安全驗收，**不是** PR #100 的延伸程式修改。
