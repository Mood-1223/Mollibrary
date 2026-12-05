# 全局说明

- `[claude-code:unrecognized_model] {"model":...}` 是本机 Claude Code 启动时输出的 stderr 诊断，不代表失败。判断调用成败以退出码和 stdout 为准；需要干净输出时用 `claude -p --output-format json` 或丢弃 stderr（`2>/dev/null`）。
- 经 open.bigmodel.cn（GLM）调用 Claude Code 时，auto mode / plan mode 的服务端安全检查不可用，会报 `Auto mode can't check actions in this session`。实现类任务显式加 `--permission-mode acceptEdits`；这是权限模式问题，与模型路由无关。
- 诊断 Claude 是否可调用时，不要丢弃 stderr，并用超时包裹：`timeout 120 claude -p --output-format json '...' 2>&1`。GLM 高峰期可能瞬时拥堵，Claude 会静默重试；本机 `API_TIMEOUT_MS=3000000`（50 分钟）意味着请求停滞时会长时间无输出，而非立即报错。Claude 2.1.332 起，`-p` 对常开 stdin 管道有 3 秒防呆，会警告后继续，无需强制 `</dev/null`。
- 用户已明确授权：今后凡用户要求调用 Claude Code（GLM），均可按需在沙箱外执行，无需重复询问这项授权；仍遵守平台权限审核、Claude 调用时段和任务范围限制。
