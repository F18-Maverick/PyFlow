# 验证与验收

## 局部验证

每笔随提交验证，不能集中拖到最后。产品原子用计划已定的验收命令和仓库已有测试验证。
不得依赖后续独立步骤新增的测试。新测试单独提交并验证通过后，追加到总体报告，注明对应产品原子。

### 独立快照

1. 执行侧交付候选版本和实际结果。审查侧独立取得规则、契约、检查器和验收输入的获批版本，
   核对基线、候选、逐笔和累计差异。另列暂存、未暂存、未跟踪路径及历史越界处置，不能只看最后的净差异。
2. 从指定提交导出干净快照，分别隔离构建、运行、缓存和输出目录，确认实际导入模块及构建产物来自对应快照。
   记录提交号、系统、解释器、工具版本和工作目录。不得借用工作区、其他版本的安装或后续新增测试。
3. 按冻结条件在隔离环境独立复跑。每项列明适用版本、前置条件、命令、触发点、观察对象、应有值、禁止结果、超时和证据位置。
   若命令只输出观察值，另列逐项判定、理由和判定人。
4. 逐次记录实际范围、节点标识、退出码、通过、失败、跳过、重试及原始结果位置，保留首次失败。
   收集和运行分别记账，新增节点只计入包含它的快照。后补结果单列，不得回填原提交。
5. 对照[测试反例](testing.md#反例与独立复核)和下列判据交审。执行者不得为消除失败而修改验收依据或审查结果。

### 运行时观察与结论

对每条路径实际触发正常对照和指定故障，证明故障确已命中。在同一操作内按顺序记录事件、资源所有者、借用代次、
各次清理尝试、错误码及完成通知时的状态。并发交接用事件控制两种先后顺序，复核相邻分支和组合故障。
例如端口归还时仍在监听，即使文件内容正确且用例通过也须拒绝。仅文件存在、列表清空或进程成功退出均不足以放行。
记录必要状态，原始证据同样禁止保存密钥、令牌、文件正文或未脱敏日志。

| 结论 | 条件 |
|---|---|
| 通过 | 获批条件逐项满足，必要证据齐全 |
| 拒绝 | 观察到禁止结果、断言接受错误输入、越界或混用快照 |
| 待人工判断 | 观察值、职责或例外仍需裁决，列出问题和责任人 |
| 未完成 | 环境不可用、命令运行失败、超时、缺目标节点、故障未命中或缺证据 |

仅在全部条件满足且人工判断闭合后申请人类放行。总验收沿用上述取证与判定，缺证据的路径按实际覆盖程度标注。

### 现成工具取证

规划时逐项指定适用命令、路径、预期和超时。[开发环境的可选安装](../../README.md#optional-tools-for-agent-development-and-audits)仅供开发使用，取证时按下文独立准备工具。
开发交审前由执行侧运行，审查侧在指定的隔离快照独立复跑。产品交审比较批准基线与候选，存量审计只查审计卡圈定的范围。
从受审源码根目录按计划限定目标，只读扫描，禁止自动修复。工具、缓存、构建、日志和结果均放在受审快照之外。
受审目录内禁止同步、构建或用 `uv run` 启动工具。即使虚拟环境外置，仅查版本也可能触发项目构建并写入源码目录。
双方分别记录版本、命令、实际文件和节点、跳过提示、退出码、命中位置与处置，按上节判定。
缺工具、规则未启用、目标漏扫、空扫描、命令失败或超时均记未完成。确无适用文件须说明理由，不得记为已运行。

**范围与版本**　用系统 Git 在源仓库核对。将 `BASE` 和 `CANDIDATE` 设为可取回的已审提交和待审提交，先按相邻提交检查，再从任务基线检查累计差异。

```bash
set -euo pipefail
git --version
BASE=$(git rev-parse --verify "${BASE:?}^{commit}")
CANDIDATE=$(git rev-parse --verify "${CANDIDATE:?}^{commit}")
git merge-base --is-ancestor "$BASE" "$CANDIDATE"
git log --reverse --format='%H %s' "$BASE..$CANDIDATE"
git diff --check "$BASE" "$CANDIDATE"
git diff --name-status "$BASE" "$CANDIDATE"
git diff --numstat "$BASE" "$CANDIDATE"
git status --short --untracked-files=all
git diff "$BASE" "$CANDIDATE"
```

逐笔核对白名单和接口，历史越界即使后来撤回也须记录处置。仅批准产品文件却混入测试时拒绝。
基线不符、批准缺失或残留无法解释时暂停。未提交工作区只能预检。

**只读扫描准备**　在源仓库用 Bash 和 GNU 工具执行。每个受审提交 `REV` 分别准备，`TOOL_REV` 固定为获批的工具提交，
历史快照没有 agents 组时也用同版工具。按计划为每条命令设置超时 `LIMIT`（如 `120s`）。临时目录和已有 uv 缓存须为外部可写绝对路径。

```bash
set -euo pipefail
REV=$(git rev-parse --verify "${REV:?}^{commit}")
TOOL_REV=$(git rev-parse --verify "${TOOL_REV:?}^{commit}")
work=$(mktemp -d)
printf 'REV=%s TOOL_REV=%s work=%s\n' "$REV" "$TOOL_REV" "$work"
src="$work/src"
bin="$work/agents/bin"
mkdir "$src" "$work/tools" "$work/tmp"
export TMPDIR="$work/tmp" UV_CACHE_DIR="${UV_CACHE_DIR:-$work/cache}" RUFF_CACHE_DIR="$work/ruff-cache"
git archive "$TOOL_REV" pyproject.toml uv.lock | tar -xf - -C "$work/tools"
(cd "$work/tools" && UV_PROJECT_ENVIRONMENT="$work/agents" \
  timeout "${LIMIT:?}" uv sync --locked --only-group agents --no-install-project)
git archive "$REV" | tar -xf - -C "$src"

snapshot_manifest() (
  cd "$src" || exit 91
  find . -printf '%y %p\0' | LC_ALL=C sort -z || exit 91
  find . -type f -print0 | LC_ALL=C sort -z | xargs -0 -r sha256sum --zero
)
snapshot_manifest >"$work/before" || exit 91
static_check() (
  local name=$1 rc=0
  shift
  packages() {
    [[ ${PROJECT_PYTHON:-} == /* ]] || exit 91
    cd "$work" || exit 91
    timeout "$LIMIT" uv pip list --python "$PROJECT_PYTHON" >"$work/$name.packages-$1" || exit 91
  }
  compare() {
    cmp "$@" || case $? in
      1) exit 90 ;;
      *) exit 91 ;;
    esac
  }
  if [[ $1 == uvx ]]; then packages before; fi
  cd "$src" || exit 91
  # 先打开输出文件，避免把重定向失败当成工具命中。
  exec 3>"$work/$name.out" 4>"$work/$name.err" || exit 91
  timeout "$LIMIT" "$@" >&3 2>&4 || rc=$?
  printf '%s\n' "$rc" >"$work/$name.status" || { echo "$name rc=$rc" >&2; exit 91; }
  snapshot_manifest >"$work/$name.after" || exit 91
  compare "$work/before" "$work/$name.after"
  if [[ $1 == uvx ]]; then
    packages after
    compare "$work/$name.packages-before" "$work/$name.packages-after"
  fi
  exit "$rc"
)
```

以下静态命令逐项直接调用 `static_check`，包括查版本和配置。每次用新名称或新目录保留首次证据，仅留存允许记录的输出。
即使非零退出或超时，也先在 `.status` 记原退出码，再比对扫描前后的完整相对路径集合和每个文件的 SHA-256。
路径、内容或包清单变化返回 90，拒绝。取证或比对失败返回 91，记未完成。只有比对一致才返回原退出码。
直接调用时非零会中止脚本，用 `if` 或 `||` 捕获时也须先核对证据，不能将 90 或 91 当作正常命中。

**重复实现**　Python 实现或测试有复制风险时，对两份快照运行下列命令。

```bash
static_check jscpd-version "$bin/jscpd" --version
static_check jscpd-scan "$bin/jscpd" --format python PyFlow test
```

核对实际扫描范围和前后重复位置，发现候选暂停提审。结合差异人工核对职责和资源所有权，不能由重复率或零命中推断语义。

**断言和辅助函数**　按计划指定的本地模式与目标测试运行固定版本 Semgrep。下面的历史示例查找放宽接入检查的调用。
用 uvx 隔离工具，项目锁不固定其传递依赖。将 `PROJECT_PYTHON` 指向独立项目环境的解释器绝对路径，
由 `static_check` 比较调用前后的 `uv pip list`，确认项目环境未被更改。

```bash
export SEMGREP_LOG_FILE="$work/semgrep.log" SEMGREP_SETTINGS_FILE="$work/semgrep.yml"
export SEMGREP_VERSION_CACHE_PATH="$work/semgrep-version-cache"
static_check semgrep-version uvx --isolated --from 'semgrep==1.190.0' semgrep --version
static_check semgrep-scan uvx --isolated --from 'semgrep==1.190.0' semgrep scan --metrics=off --error \
  --lang python -e '_assert_receive_announcements(..., allow_extra=True, ...)' \
  test/integration/network_api/test_server_manual_bind.py
```

核对扫描成功且覆盖目标后，区分无命中（0）、命中（`--error` 下为 1）和执行错误。
对比目标用例内部的新增和撤销，文件其他位置可能已有命中。还要按[反例要求](testing.md#反例与独立复核)实测错误输入。

**测试节点**　获授权后，另从同一受审提交导出允许构建的测试副本。pytest 查版本、收集和运行均限于该副本，
使用独立 dev 环境，禁止借用工具环境。分别记录收集与运行结果。将 `NODE` 设为计划指定的完整节点标识，逐个运行。

```bash
mkdir "$work/test-src"
git archive "$REV" | tar -xf - -C "$work/test-src"
(
  cd "$work/test-src"
  export UV_PROJECT_ENVIRONMENT="$work/dev"
  timeout "$LIMIT" uv run --locked --group dev pytest --version
  timeout "$LIMIT" uv run --locked --group dev pytest --collect-only -q
  timeout "$LIMIT" uv run --locked --group dev pytest -q "${NODE:?}"
)
```

比较节点身份、跳过情况和实际断言结果，仅收集不证明通过。全仓 Python 结构变化另按[混合嵌套规则](implementation.md#d4-混合嵌套)逐路径核对。

### Ruff PLR1702

涉及 Python 结构或本规则配置变化时，按上节取证要求在基线和候选分别运行以下命令。两侧用相同的锁定版本，禁止用命令行额外开启预览或选规则来掩盖配置缺失。
将 `--show-files` 结果逐项对照两侧各自的[全仓 Python 清单](implementation.md#d4-混合嵌套)。按目录逐个指定代表文件 `FILE`，每次用不同编号 `N` 保存设置。

```bash
static_check ruff-version "$bin/ruff" --version
static_check ruff-files "$bin/ruff" check --no-cache --show-files .
static_check "ruff-settings-${N:?}" "$bin/ruff" check --show-settings "${FILE:?}"
static_check ruff-scan "$bin/ruff" check --no-cache --output-format json .
```

分别保存输出和退出码。核对 lint 显式预览、PLR1702 选择、嵌套上限 3 及 `test/**` 的 D1 例外。
退出 1 时按相对路径、规则、起止行列和消息逐项核对诊断。漏扫、解析失败、缺规则或工具出错记未完成，未经批准改动其他配置或规则则拒绝。

PLR1702 适用于全仓 Python，包括产品、测试、检查器、文档脚本、根目录和新增目录。
在隔离副本的 `PyFlow/network_api/connect_tcp.py` 和各目录代表文件中分别放入三层控制块、四层控制块和混合调用样本。
各文件的三层块均不得触发 PLR1702，四层块均须触发。混合调用另按 D4 判断。

正式复核用同一获批配置扫描两份源码，候选配置另验，不得覆盖检查依据。
范围扩大后显现的存量提示单列，不设数量上限。未变或减浅路径不因深度单独阻塞。
诊断可能落在旧块开头。展开整条路径按 [D4](implementation.md#d4-混合嵌套)复核，新增 `if → for → f(g(x))` 即使无提示也须提审。

**历史基线取证**　R01 放行后全仓人工 D4 即生效。R02 前按旧配置验收，同时在隔离副本验证新配置。
复核 R02 时固定同一份源码和上述样本，仅删除 `"!PyFlow/network_api/connect_tcp.py" = ["PLR1702"]`，对照两版结果。
旧配置仅 `PyFlow/network_api/connect_tcp.py` 的四层块命中，其他文件同构代码不命中。未经批准扩大提示范围则退回。
新配置按上述全仓判据核对。三层块在两版均不得命中。原文件和其他规则诊断须不变，增量只能是原文件外的 PLR1702。

## 总体报告

先交总体报告，再做总验收。将报告与证据存入[约定载体](../../AGENTS.md#任务载体约定)。

1. 逐条对照需求卡路径清单，标为覆盖、部分覆盖或未覆盖，关联对应契约、原子及证据。
2. 说明总体数据流与架构影响，核对关键分支和跨原子影响。
3. 汇总所有原子提交。
4. 列出明确未覆盖项和已知风险。
5. 分别说明对 CI、测试、依赖、公共接口的影响。
6. 给出建议验收命令和证据清单。

## 总验收

逐条执行路径枚举。涉及全局属性时，以下每条适用路径至少发起一次真实请求或传输，
用抓包、端点检查或日志检查确认属性生效。正常、错误、重连、并发和临时路径都须覆盖，包括并发临时连接。
仅有功能测试通过或代码接入记录不足以证明全局属性。

| 全局属性 | 必查范围 |
|---|---|
| 加密与传输安全 | 所有连接类型、临时连接、文件传输和错误路径 |
| 鉴权与授权 | 所有端点、内部调用及管理接口 |
| 日志脱敏 | 所有字段、异常堆栈和调试日志 |
| 审计与幂等 | 所有写路径 |
| 限流与熔断 | 所有入口 |

**TCP 加密示例**

1. 分别在控制连接、文件上传、文件下载和临时数据连接发起真实传输。
2. 逐流抓包，检查载荷为高熵密文且无可读明文特征。
3. 检查错误、重连及并发临时连接，记录每条路径的结果。
4. 检查日志中没有密钥或明文片段。

**身份与续传**　覆盖配置别名与通配绑定。以实际内容或事件判定完成，不能只看文件存在。

**通过标准**　每条路径有结论，全局属性有机械证据，未覆盖项已补完或获明确接受。
按[测试审查](testing.md#测试审查)复核测试代码，确认没有削弱断言、删除用例、掩盖失败、降低覆盖率或替换关键路径。
按[文档规则](../docs/AGENTS.doc.md#变更分类与归因)验收归因与“无需文档更新”的判断。未满足不得进入合并前闸门。

## 合并前闸门

1. 复查根规则全部红旗，重点核对 CI、测试、依赖、公共接口与统一入口。对照冻结规格核实断言未被实现反向调整。
2. 规则沉淀至少落实以下一项，通过 PR 审查。
   - 将本次约束写入 `AGENTS.md`、`CLAUDE.md` 或项目规则。
   - 增加静态检查或测试，禁止绕过统一入口。
   - 增加路径枚举验收脚本或清单。
   - 将本次 AI 典型偏差列入下次需求卡禁止事项。
3. 逐条核对计划文档清单与对应提交，确认应更新的接口文档、运维说明、变更记录已完成，不留占位。
   按[合并前文档复查](../docs/AGENTS.doc.md#合并前文档复查)检查归因、解释性、一致性及文风。
4. 核对批准记录与例外，等人类最终明确确认。未经授权不得提交远端，检查通过不授予合并或推送权限。
