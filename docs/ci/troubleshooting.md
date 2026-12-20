# CI Troubleshooting — 故障排查手冊

從**當前事件、Head SHA、run/job/step**開始定位，不只看 PR 顯示的綠色圖示。典型查詢：

```bash
gh run list --workflow llmtool-ci.yml --limit 15 --json databaseId,event,headSha,status,conclusion,url
gh run list --workflow llmtool-ci.yml --commit <FULL_SHA> --limit 10 --json databaseId,event,headSha,status,conclusion,url
gh run view <RUN_ID> --log-failed
```

上述命令僅供讀取；需要 GitHub CLI 已登入並具備 Repo 存取權。**不要因為診斷就大量重新觸發收費 CI。**

## 1. Workflow 無法啟動／Actions 用量被阻擋

**症狀：** GitHub Actions 因帳務／spending limit 無法派工、Job 沒開始，或使用量異常接近上限。

**根因可能是：** 計費額度／預算 Stop usage、帳務限制、沒有相符 trigger 或錯誤的路徑過濾。這些必須分別查證；「沒有 CI」並不等於 PASS。

**處理：** 查 Billing → Actions 使用量及 Budgets、最近 run 的排程狀態、實際觸發事件和 workflow `on` 條件。預算調整**不等於**增加測試覆蓋；不得默默加價或為了避開限額移除必要測試。Issue #99 記錄了 2026-10 的節費判斷與預算背景。

**防再發生：** 先減少真正重複的執行、不要在失敗迴圈連續 Push；保留 main／PR 的必要驗證。

## 2. 一次修改卻看到 Push + PR 兩套 CI

**症狀：** 同一 feature SHA 同時出現 `push` 與 `pull_request` 的 `llmtool CI`。

**曾經原因：** 舊 `llmtool-ci.yml` 同時監聽所有 branch 的 Push 與 PR，兩種 event 都會跑 3.9／3.14。

**解法（PR #100，已合併）：** `push` 限 `main`，保留 `pull_request` 與原有 path filters；必要時用無注入參數的 `workflow_dispatch` 做明確手動驗證。Feature branch **尚未開 PR 時不會自動跑 llmtool CI**，必須盡快開 Draft PR 或使用被授權的手動執行。不能因省錢而認定未測過的 HEAD 合格。

**驗收：** 比較同一 SHA 的 run events；正常 feature PR 改版只有 PR run，合併後 main 仍有 Push run。[PR #100 CI](https://github.com/davidcatcat/davidcattoolsproject/actions/runs/38081677441)。

## 3. CI 綠了，但不確定測試的原始碼版本

**症狀：** PR 頁面顯示成功，但在實際 checkout 中 `GITHUB_SHA` 可能是 GitHub 暫時的 Merge Ref，不是 PR 原始 Head。

**解法：** PR 以 `github.event.pull_request.head.sha` Checkout，並在測試中比對 `git rev-parse HEAD`。若 PR Head 未包含事件發生時的 Base SHA，應 FAIL，不是只有警告。

**注意：** 事件 Base SHA 是一個時間點的快照；合併前仍要取得**當下 live main**，驗證其為已審查 HEAD 的祖先，且 merge 綁定審查 SHA。詳見 [GitHub Actions Guide](github-actions-guide.md)。

## 4. `wait_ci` 找不到 PASS／出現同 SHA 紅綠並存

**症狀：** 成功的 PR run 存在，但 ai-loop 仍回報 `CIFailure`，或一直等待不到 run。

**曾經原因：** 2026-10 的實驗在**正式候選 SHA** 上用 `workflow_dispatch` 故意讓 Python 3.9 FAIL。控制器會查同一 SHA、同一 workflow 的匹配 runs；其中一個失敗，整體就拒絕。這是正確的 fail-closed 行為。

**處理：** 查 `gh run list --commit <SHA>` 的**所有匹配紀錄**。不得刪紅 run、只挑最後一次綠燈、洗掉舊紀錄或更改 controller 來假裝成功。PR #100 已移除常駐 `inject_failure`，並以真正的修復 Commit 取得新的 SHA，正常 CI 和 `wait_ci` 都通過。故障注入只能放在獨立、明確標記的非待合併測試 SHA；額外 run 亦須有費用與權限理由。

相關：舊 [負向 run 38079142443](https://github.com/davidcatcat/davidcattoolsproject/actions/runs/38079142443)、修正版 [正常 run 38081677441](https://github.com/davidcatcat/davidcattoolsproject/actions/runs/38081677441)。

## 5. Linux PASS，但 macOS 驗收仍有 Skips

2026-10 PR #100 的 Linux 3.9、3.14 每版 `1,391 tests OK (skipped=27)`；當時獨立 Review 分類為 **26 個 native Mac 必要測試 + 1 個檔案系統大小寫／別名類測試**。這是原本既有的 skip，**不是** 27 項 Mac PASS。

**處理：** 明確標示 `Linux PASS / native Mac PENDING`，只有規格要求 native Mac 的路徑在 Mac 上真正通過，才可關閉相應 release gate。切勿將模擬、Linux 或 Cloud 通過冒充 Mac 驗收。

## 6. 排查完成前的 STOP 規則

當缺少必需 CI、SHA 不一致、主分支已變動、存在未分類的產品安全失敗或無權限／預算時，保留原始證據，停止受影響的合併／發布，不更改門檻來取得綠燈。對應程序見 [safe-git](../../.claude/skills/safe-git/SKILL.md)。

## 7. `exact-head` 遠端測試模組慢／疑似掛起、被停後記錄為 timeout

**症狀：** `exact-head` 遠端測試的測試模組跑得很慢、看似掛起，或 run 被停止、記錄為 `timeout`。

**曾經原因：** 2026-12-15 之前，模組會在 180 秒被終止，看不到最後一行、測試計數為零。就 [Issue #4286](https://github.com/davidcatcat/davidcattoolsproject/issues/4286) 而言，讀程式碼找不到不會結束的等待：該模組是慢、不是掛起，原因是前一個傍晚合併的變更所新增的重複工作，已在 [PR #4287](https://github.com/davidcatcat/davidcattoolsproject/pull/4287) 修正。自 2026-12-15 起（[PR #4281](https://github.com/davidcatcat/davidcattoolsproject/pull/4281)、[Issue #4275](https://github.com/davidcatcat/davidcattoolsproject/issues/4275)），`exact-head` 遠端測試不再有每個測試模組的時間上限；run 僅受其 session 限制，被停止的 run 會記錄為 `timeout`，並標出模組與進行中的測試。

**處理：** 慢的模組不是掛起的模組。重跑前先檢查修正是否已包含在被測的 head：遠端測試執行的是 pull request head 的程式碼，只在 main 上的修正不會讓沒有包含它的 head 變快，而 runner 自身的規則取自 main。Owner 對這類案例的方向是找出並移除原因，不新增或延長時間上限；測試不得以 real-time 的餘裕而 PASS 或 FAIL（[Issue #4258](https://github.com/davidcatcat/davidcattoolsproject/issues/4258)）。

## 8. Linux CI Offline 測試分片一次只看到一個失敗模組

**症狀：** 失敗的 PR 上，Linux CI 的 Offline 測試分片每個分片各只顯示一個失敗模組，修好重跑後又出現新的失敗模組；2026-12-19 有兩個 pull request 因此連續需要數次修正，因為每次 run 都顯示新的一個。

**曾經原因：** 在 [Issue #4631](https://github.com/davidcatcat/davidcattoolsproject/issues/4631) 的變更合併之前，Linux CI workflow 的 Offline 測試分片步驟讓它的三個分片各自在第一個失敗的模組處停止，所以一次 run 每個分片最多只顯示一個失敗模組。

**處理：**
- 在測試機上（**絕不是 Owner 的 Mac**），為 pull request head 與它跟 main 的 merge base（`git merge-base`）各建立一份 archive。
- 一次一個地執行 `tools/llmtool/tests` 的每個模組與 `scripts/test_*.py` 的每個檔案；同一台機器上絕不同時跑兩個 run；若變更觸及 per-user 路徑，把 `XDG_CONFIG_HOME` 設成 hosted runner 上的設定。
- 每個失敗的模組在 merge base 上再執行一次。
- 只保留在 head 失敗、在 base 通過的模組；在兩者都失敗的模組視為環境或既有問題。
- 列出完全被 skip 的模組及其 skip 原因。
- 通過之後，檢查測試機的實際 home 是否有測試留下的檔案，只移除那些檔案。

## 9. 新增測試模組讓 `test_fixture_check` 在一個 Linux offline 分片失敗

**症狀：** 加入含看起來像 credential 或 token 的字串常數（例如 password、API key、token）的新測試模組的 pull request，會讓 Linux CI 的 Offline 測試分片在 `test_fixture_check` 中有一個分片失敗，並指出新模組與其所在的行。2026-12-20 有 PR #4666 以此方式失敗，當時的修正是規格更正：把新模組列入 `SCREEN_TOOL_TEST_MODULES`，並在每個 sample 正上方放上 label。

**曾經原因：** `test_fixture_check` 的測試 `test_repository_check_passes_against_real_baseline` 會解析（但不匯入）每個測試模組，逐一模組統計「合併後」看起來像 credential 或 token 的字串常數；當某模組的數目超過 `tools/llmtool/tests/fixture_check_baseline.json` 中它的項目就失敗（沒有項目的模組以 0 計）。測試螢幕本身的模組列在 `tools/llmtool/scripts/fixture_check.py` 的 `SCREEN_TOOL_TEST_MODULES` 中（例如 `test_test_output_excerpts`、`test_high_debug`）；在被列出的模組中，若 sample 正上一行是 `fixture_check.py` 定義為 `LABEL` 的 label comment，該 sample 就不計入，但 label 在未被列出的模組中沒有效果。baseline 檔案記錄的是舊債，方向是縮小，不該調高。

**處理：**
- 若該模組測試螢幕：把它加入 `scripts/fixture_check.py` 的 `SCREEN_TOOL_TEST_MODULES`（`scripts/fixture_check.py` 需在 Task 的 write list 中），並在每個 sample 正上方放一列 label。
- 不要調高 `tools/llmtool/tests/fixture_check_baseline.json` 中該模組的數目。
- 不要只在執行期建立 sample 以規避檢查。
- 不測試螢幕的模組根本不應持有這樣的 sample。

## 10. 同一個測試在 main 與多個不相干的開放 pull request 同時失敗

**症狀：** 同一個測試（例如 `tools/llmtool/tests/test_lifecycle_trust_listed_2793.py` 中 pin legacy trust 檔案位置的測試）在 main 上失敗，也在多個互不相干的開放 pull request 上失敗；stepper 常把這些失敗回報為超出該 pull request 範圍，或列為 required CI 失敗。2026-12-20 的 [PR #4661](https://github.com/davidcatcat/davidcattoolsproject/pull/4661) 在 `tools/llmtool/tests/test_lifecycle_trust_listed_2793.py` 中把 legacy trust 檔案 pin 在 `XDG_CONFIG_HOME` 絕對路徑的正下方，稍後合併的 [PR #4621](https://github.com/davidcatcat/davidcattoolsproject/pull/4621)（commit [3dfccc24](https://github.com/davidcatcat/davidcattoolsproject/commit/3dfccc24)）把 per-user 設定目錄移到該值下的 `llmtool` 子目錄，main 的 Linux shard 1 隨即失敗，而在 3dfccc24 之後切出 head、該 shard 跑到此測試的每個開放 pull request 也都失敗。

**曾經原因：** `llmtool-linux-ci.yml` 檢查出 pull request 的 head commit 並直接測試那個 head 本身，不是它與 main 的 merge。因此在破壞性合併（3dfccc24）之後切出的 head 仍持有舊的 `tools/llmtool/tests/test_lifecycle_trust_listed_2793.py`，CI 在任何重跑中測到的都是 head 上那個已壞的檔案。

**處理：**
- 先修好 main（測試修正在 [PR #4676](https://github.com/davidcatcat/davidcattoolsproject/pull/4676) 合併為 [ef1202fa](https://github.com/davidcatcat/davidcattoolsproject/commit/ef1202fa)）。
- 在重跑任何失敗 job 之前，先比較失敗檔案在 head 與 main 的修正版：若 head 持有舊版，用 `gh pr update-branch` 讓該 pull request 取得 main 上的修正，產生新的 head；執行前先確認該 pull request 沒有進行中的 Mac CI run。
- 在新的 head 上重新執行 CI；若變更觸及 sensitive path，在新的 head 上重新執行需要的 security review。
- 重跑（rerun）只對不存在於 head 的失敗有效，例如 runner capacity；對頭上有壞檔案的情況，不要在上面花任何修復功夫。
- `gh pr update-branch` 同時讓落後 main 的純文件 pull request 停止執行 Linux code shards：classify step 比較 pull request head 與 main 的 tip（[Issue #4680](https://github.com/davidcatcat/davidcattoolsproject/issues/4680)）。

## 11. Linux 通過，Mac CI 在 setUp 以 `TASK_STORE_UNAVAILABLE` 出錯

**症狀：** 在未解析臨時目錄路徑之下建立 `TaskStore`（`tools/llmtool/task_store.py` 的 `TaskStore`）的測試，會 Linux 通過、在 Mac CI 以 `TASK_STORE_UNAVAILABLE` 於 setUp 出錯。2026-12-20 的 [PR #4696](https://github.com/davidcatcat/davidcattoolsproject/pull/4696)（`tools/llmtool/tests/test_usage_export_4139.py`）四個測試都在 Mac CI 的 setUp 出錯；先前 [PR #4684](https://github.com/davidcatcat/davidcattoolsproject/pull/4684)（commit [7f2988ab](https://github.com/davidcatcat/davidcattoolsproject/commit/7f2988ab)）修正的 `tools/llmtool/tests/test_completion_evidence_cap_4648.py` 是同一案例。

**曾經原因：** `tools/llmtool/task_store.py` 的 `TaskStore` 開啟 store root 時以 `O_NOFOLLOW` 一次開啟一個 path component，root 路徑若經過符號連結就會失敗為 `TASK_STORE_UNAVAILABLE`。macOS 的預設臨時目錄在 `/var` 之下，而 `/var` 是指向 `/private/var` 的符號連結；Linux 上不是，所以同一測試在 Linux CI 通過、在 Mac CI 出錯。

**處理：**
- 建立 store path 之前先解析臨時目錄路徑，如同 `tools/llmtool/tests/test_completion_evidence_cap_4648.py` 的 `setUp` 所做的。
- 檢查同一模組中其他以臨時目錄建立 store 的路徑。
