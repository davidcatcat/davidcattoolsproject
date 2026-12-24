# 用聊天請 AI 幫你做專案

這頁寫給不寫程式、想請 AI 在自己的專案上工作的人。給 AI 讀的頁面是[《AI 當你的專案 PM》](ai-pm-for-your-project.md)；你不需要先背指令。

## llmtool 是什麼

llmtool 是一套命令列工具，讓你在自己的電腦上，用 AI 程式處理已註冊的專案。你用平常的話說出想要的結果，AI 會當 PM（專案經理），把希望整理成 Task（任務），再安排實際動手的 AI（Worker）修改、檢查、審查，必要時向 GitHub 提出變更請求（pull request）並合併。

## 只需做一次的事

以下每件事都只需做一次，做法在連結的頁面與章節：

- **安裝 llmtool**：見[第 2 步：安裝](a13-install-guide-draft.md#step-2-install-the-npm-package)、[第 4 步：執行檢查](a13-install-guide-draft.md#step-4-run-llmtool-doctor)、[第 5 步：設定](a13-install-guide-draft.md#step-5-run-llmtool-setup-or-use-the-separate-steps)與[設定後選擇模型和角色](a13-install-guide-draft.md#choose-models-and-roles-after-setup)。
- **登入 AI 程式（例如 Claude Code）與 GitHub**：AI 程式各自使用自己的登入，見 [AI 程式登入](ai-program-sign-in.md)與 [Claude 的登入步驟](ai-program-sign-in.md#claude)；兩個 GitHub 帳號與 AI 專用的 GitHub 登入，見[設定 GitHub 登入與 AI 登入](a13-install-guide-draft.md#set-up-your-github-logins-and-ai-sign-in)。
- **註冊你的專案**：見[第 6 步：註冊專案](a13-install-guide-draft.md#step-6-register-a-project)。
- **給予外部寫入同意**（允許 llmtool 把變更送到 GitHub 等外部地方）：見[第 7 步：用終端機給予同意](a13-install-guide-draft.md#step-7-grant-consent-interactively)。
- **允許一個 Worker 工作**：見[允許一個 Worker（預設暫停）](a13-first-project-task.md#2-allow-one-worker-starts-paused)與 [Worker 設定檔的欄位和修改方式](optional-user-settings.md#worker-dispatchjson-which-workers-may-run)。

## 每次開始怎麼做

1. 在電腦上打開你的專案資料夾，開啟終端機，輸入 `claude` 開啟 Claude Code。
2. 對 Claude 說，例如：「請你當這個專案的 PM，先讀 `llmtool guide ai-pm-for-your-project` 印出的頁面，再照著頁面帶我開始。」
3. 這句所說的頁面就是[《AI 當你的專案 PM》](ai-pm-for-your-project.md)。Claude 會先確認你的專案，再一步步處理；需要你決定時，它會一次問一個問題。

## 怎麼說出一個好願望

好的願望要說出兩件事：**完成後哪裡會不一樣**，以及**你要怎麼看出來**。例如：

- 「請把首頁的錯字改好，改完後我打開首頁就看不到那個錯字。」
- 「請讓下載按鈕在手機上也能按，完成後我用瀏覽器的手機模式就能按下載。」
- 「請把安裝說明改成新手看得懂的三個步驟，完成後第一次使用的人照著做就能完成安裝。」

不用先想技術名詞，用平常的話說出想要的結果和看出結果的方法即可。

若沒有合適的未關閉 Issue，Claude 會在你同意後把你的願望寫成 GitHub 上的一個 Issue；專案若是公開的，所有人都能讀到。

## 工作進行中會發生什麼

Claude 會先用一兩句話重述它理解的內容和將做的事。它會先告訴你結果，再說明代表什麼、下一步是什麼；需要你決定時，一次只問一個問題，而且只在無法繼續時才問。它可能問你專案是哪一個、要處理哪個 GitHub Issue（問題單），或在不確定時問你要用哪個 Worker 工作；能從設定讀到的，不會叫你重貼。碰到拒絕或看不懂的情況，它會用白話解釋，不會只丟代號。

執行修改或審查可能要好幾分鐘，終端機和聊天視窗要一直開著，不要關掉。長時間的步驟可能在背景進行，等它結束再回答。

## 只有你能做或決定的事

只有你能登入 AI 程式和 GitHub、給予或撤回外部寫入的同意、決定或修改設定、決定花費，以及決定放棄 Task（任務）。AI 不會替你決定這些事，也不會為了繞過拒絕而改設定、改紀錄或改權限。

**不要把密碼、金鑰、驗證碼或任何登入資料貼進聊天。** AI 不會向你索取，也不需要讀取你的登入資料；登入請由你在自己的程式或終端機完成。

## 事情停住時怎麼說

若工作停下來，或你不確定發生什麼事，可以問：

> 「現在發生了什麼事？已經完成的部分會留下嗎？接下來會怎樣？」

AI 應該說明白發生什麼、哪些成果會保留、下一步是什麼，以及需要你做什麼決定。若它只給你看不懂的代號，請它用白話解釋。

## 第一版與已記錄執行的界線

- 第一版目前可在你自己的 Mac 上使用。
- 目前有兩次從 Task 到合併的完整執行記錄，兩次都在使用 Intel 處理器的 Mac 上：2026-12-23（[當天的記錄](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8007064985)）和 2026-12-24（[當天的記錄](https://github.com/davidcatcat/davidcattoolsproject/issues/2793#issuecomment-8020892649)）；第二次有兩個專案，Claude 和 OpenCode 分別當 Developer，並有另一位 AI 的審查和 GitHub 上的檢查。
- 只靠聊天完成的一次執行，目前還沒有記錄。
- npm（安裝 JavaScript 套件的工具）上還沒有發布任何套件，所以現在不能照著安裝指令直接安裝。
