/** 命令面板与运行创建表单。 */
import { useState } from 'react'
import { Command } from 'cmdk'
import { useNavigate } from 'react-router-dom'
import { LockKeyhole, ArrowRight } from 'lucide-react'
import { toast } from 'sonner'
import { useRuns, useView, client } from '../../stores/runStore'
import { ui, toggle } from '../../stores/uiStore'
import { replay } from '../../stores/replayStore'
import { Modal } from '../ui/common'
import { kinds, templates } from '../../design/semantic'
import { initial } from '../../core/reducer/runReducer'
import { api } from '../../core/transport'
import type { TaskKind } from '../../domain/types'
import { useSessions, newSession } from '../../stores/sessionStore'
const close = () => ui.setState({ dialog: '' })
/** 提供跨资源定位和任务创建。
 * @returns 当前对话框
 */
export default function Commands() {
  const sessions = useSessions().data ?? []
  const s = useView(),
    runs = useRuns().data ?? [],
    go = useNavigate(),
    pos = replay((x) => x.pos)
  const [task, set] = useState<TaskKind>('attribution'),
    [goal, edit] = useState(templates.attribution),
    [thinking, think] = useState(false),
    [deadline, limit] = useState(300),
    [busy, wait] = useState(false)
  const create = ui((x) => x.dialog) === '新建运行'
  function jump(url: string) {
    close()
    go(url)
  }
  const base = '/runs/' + (s.run_id || runs[0]?.run_id)
  return create ? (
    <Modal title="新建运行" close={close}>
      <div className="grid grid-cols-3 gap-2">
        {(Object.keys(kinds) as TaskKind[]).map((k, i) => (
          <button
            key={k}
            className={
              'flex-col items-start! py-4! ' + (task === k ? 'chosen border-[var(--plan)]!' : '')
            }
            onClick={() => {
              set(k)
              edit(templates[k])
            }}
          >
            <span className="mono plan">0{i + 1}</span>
            {kinds[k]}
          </button>
        ))}
      </div>
      <label className="stack">
        任务目标
        <textarea value={goal} onChange={(e) => edit(e.target.value)} rows={3} />
      </label>
      <select aria-label="评测数据包">
        <option>evalops_v1 · 8 条样本 · 规范 v1.0</option>
      </select>
      <div className="box pad stack">
        <div className="row">
          <LockKeyhole />
          由服务端策略锁定
        </div>
        <code>deepseek-flash · 最大调用 30 次 · restricted_docker</code>
      </div>
      <div className="between">
        <label>
          思考模式{' '}
          <select onChange={(e) => think(e.target.value === '开启')}>
            <option>关闭</option>
            <option>开启</option>
          </select>
        </label>
        <label>
          截止时间（秒）{' '}
          <input
            type="number"
            min="60"
            value={deadline}
            onChange={(e) => limit(Number(e.target.value))}
          />
        </label>
      </div>
      <button
        className="primary"
        disabled={!goal.trim() || !!pos || busy || deadline < 60}
        onClick={async () => {
          wait(true)
          try {
            const r = await api.createRun({
              goal,
              task_kind: task,
              dataset: 'evalops_v1',
              config: { ...initial.config, thinking, deadline },
            })
            void client.invalidateQueries({ queryKey: ['runs'] })
            jump('/runs/' + r.run_id)
          } catch (e) {
            toast.error(String(e))
            wait(false)
          }
        }}
      >
        开始运行
        <ArrowRight />
      </button>
    </Modal>
  ) : (
    <Modal title="命令面板" close={close}>
      <Command>
        <Command.Input autoFocus placeholder="搜索运行、文件、Span 或 case_id" />
        <Command.List>
          <Command.Empty>未找到匹配项</Command.Empty>
          <Command.Item
            disabled={!!pos}
            onSelect={() =>
              void newSession()
                .then(jump)
                .catch((e) => toast.error(String(e)))
            }
          >
            新建会话
          </Command.Item>
          <Command.Item onSelect={() => jump('/sessions')}>会话工作台 · G S</Command.Item>
          {sessions.map((s) => (
            <Command.Item key={s.session_id} onSelect={() => jump('/sessions/' + s.session_id)}>
              会话 · {s.title} · {s.session_id}
            </Command.Item>
          ))}
          <Command.Item disabled={!!pos} onSelect={() => ui.setState({ dialog: '新建运行' })}>
            新建运行
          </Command.Item>
          <Command.Item
            onSelect={() => {
              toggle()
              close()
            }}
          >
            切换主题
          </Command.Item>
          <Command.Item onSelect={() => jump('/settings')}>切换演示场景</Command.Item>
          {runs.map((x) => (
            <Command.Item key={x.run_id} onSelect={() => jump('/runs/' + x.run_id)}>
              {x.run_id} · {x.goal}
            </Command.Item>
          ))}
          {s.files.map((f) => (
            <Command.Item
              key={f.path}
              onSelect={() => jump(base + '/files?path=' + encodeURIComponent(f.path))}
            >
              {f.path}
            </Command.Item>
          ))}
          {s.spans.map((x) => (
            <Command.Item key={x.id} onSelect={() => jump(base + '/trace?span=' + x.id)}>
              {x.id} · {x.name}
            </Command.Item>
          ))}
          {Array.from({ length: 8 }, (_, i) => (
            <Command.Item key={i} onSelect={() => jump(base + '/files?path=eval_run.jsonl#L' + (i + 1))}>
              case_00{i + 1}
            </Command.Item>
          ))}
        </Command.List>
      </Command>
    </Modal>
  )
}
