import { useEffect, useState } from 'react'
import { apiV2Path, wowApi } from '@wow-mini/api-client'

import styles from './WebApp.module.scss'

type Health = 'checking' | 'ready' | 'partial' | 'blocked' | 'unavailable' | 'stale'
const labels: Record<Health, string> = {
  checking: '正在检查服务', ready: '服务正常', partial: '部分服务不可用',
  blocked: '服务不可用', unavailable: '服务连接异常', stale: '状态已过期',
}
const lanes = [
  ['worker_chat', '对话'], ['worker_simc', '魔兽模拟'],
  ['worker_poe2', 'POE2 构筑导入与计算'], ['worker_poe2_import', 'POE2 角色导入'],
] as const

const causes = new Map([
  ['WORKER_CHAT_MODE_MISMATCH', '配置不一致'], ['WORKER_METRICS_UNAVAILABLE', '状态未知'],
  ['WORKER_LEASE_EXPIRED', '任务中断'], ['WORKER_EXECUTION_STALLED', '执行超时'],
  ['WORKER_POLL_STALE', '暂未响应'], ['WORKER_QUEUE_DELAYED', '排队过久'],
])

type Readiness = { status?: string; sampledAt?: string; stale?: boolean; components?: Record<string, { status?: string; code?: string }> }

export default function WebServiceHealth() {
  const [health, setHealth] = useState<Health>('checking')
  const [affected, setAffected] = useState('')
  useEffect(() => {
    let disposed = false
    let pending = false
    const check = async () => {
      if (pending || document.visibilityState === 'hidden') return
      pending = true
      try {
        const result = await wowApi.transport.request<Readiness>(apiV2Path('/health/readiness'), {
          auth: { kind: 'public' }, baseUrl: 'web-auth', timeoutMs: 8000,
          fallback: () => ({}),
        })
        const status = result.payload?.status
        if (disposed) return
        const next = !result.fromFallback && (status === 'ready' || status === 'partial' || status === 'blocked')
          ? result.payload.stale && status !== 'blocked' ? 'stale' : status
          : 'unavailable'
        setHealth(next)
        setAffected(next === 'partial' || next === 'blocked' ? lanes
          .filter(([key]) => ['partial', 'blocked'].includes(result.payload.components?.[key]?.status ?? ''))
          .map(([key, name]) => name + (causes.get(result.payload.components?.[key]?.code ?? '') ?? '')).join('、') : '')
      } catch {
        if (!disposed) { setHealth('unavailable'); setAffected('') }
      } finally {
        pending = false
      }
    }
    const onVisibility = () => {
      if (document.visibilityState === 'visible') {
        setHealth('checking'); setAffected('')
        void check()
      }
    }
    void check()
    const timer = window.setInterval(() => void check(), 60_000)
    document.addEventListener('visibilitychange', onVisibility)
    return () => {
      disposed = true
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', onVisibility)
    }
  }, [])

  const label = affected ? `${labels[health]}（${affected}）` : labels[health]
  return <span className={styles['serviceHealth'] ?? ''} data-health={health}
    role="status" aria-label={label} title={label} tabIndex={affected ? 0 : undefined}>
    {affected && <span className={styles['healthDetail']} aria-hidden="true">{label}</span>}
  </span>
}
