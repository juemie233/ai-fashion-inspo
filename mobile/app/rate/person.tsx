/** 人物优先评分：按「最缺评分」的博主排队，逐张给该博主未评分图片打分。
 *
 * 移植自 Web 端 PersonRatingView + usePriorityRating（2026-12-20）：
 * - 队列 GET /api/bloggers/rating-priority（已评占比 → 已评数 → 图片数 → id）；
 * - 当前博主的未评分图片 GET /api/bloggers/{id}/random?unrated=true&media_type=image；
 * - 评分点星即提交（PATCH /inspirations/{id}），500ms 后自动换下一张/下一位；
 * - 移入垃圾桶前必须选原因（TrashReasonSheet，选项与 Web 端一致）；
 * - 只在「穿搭博主」维度（Web 端模特 tab 也没有作品评分入口）。
 */

import { useCallback, useEffect, useRef, useState } from 'react'
import { ActivityIndicator, Alert, ScrollView, StyleSheet, View } from 'react-native'
import { Image } from 'expo-image'
import { useSafeAreaInsets } from 'react-native-safe-area-context'
import AppText from '../../components/ui/AppText'
import Button from '../../components/ui/Button'
import EmptyState from '../../components/ui/EmptyState'
import ErrorState from '../../components/ui/ErrorState'
import StarRating from '../../components/ui/StarRating'
import TrashReasonSheet from '../../components/TrashReasonSheet'
import {
  fetchBloggerRandomUnratedImage,
  fetchBloggerRatingPriority,
  getFileUrl,
  rateInspiration,
  trashInspiration,
  type BloggerRatingPriorityItem,
  type PersonRatingImage,
  type TrashReason,
} from '../../services/api'
import { useInspirationStore } from '../../hooks/useInspirations'
import { useStyles, useTheme } from '../../hooks/useTheme'
import { platformLabel } from '../../constants/labels'
import { apiErrorMessage } from '../../utils/apiError'
import { successFeedback, warningFeedback } from '../../utils/haptics'
import { ratingLabel } from '../../utils/rating'
import {
  averageText,
  coveragePercent,
  queueHint,
  sortPriorityQueue,
  withImageRemoved,
  withRatingApplied,
} from '../../utils/priorityRating'
import type { Theme } from '../../constants/theme'

/** 评分成功后自动换下一张的延迟（毫秒）：留出「已评 N 星」的反馈时间（与 Web 端一致） */
const NEXT_DELAY_MS = 500

/** 图片信息摘要：入库时间 / 审核状态 / 收藏（人物素材接口没有来源字段） */
function metaText(row: PersonRatingImage): string {
  const parts: string[] = []
  if (row.created_at) parts.push(`入库 ${new Date(row.created_at).toLocaleDateString('zh-CN')}`)
  if (row.quality_status === 'approved') parts.push('已通过审核')
  else if (row.quality_status === 'rejected') parts.push('已被拒绝')
  if (row.is_favorite) parts.push('已收藏')
  return parts.join(' · ')
}

export default function PersonRatingScreen() {
  const theme = useTheme()
  const styles = useStyles(makeStyles)
  const insets = useSafeAreaInsets()
  const apiBaseUrl = useInspirationStore((s) => s.apiBaseUrl)
  const fetchInspirations = useInspirationStore((s) => s.fetchInspirations)

  const [queue, setQueue] = useState<BloggerRatingPriorityItem[]>([])
  const [queueTotal, setQueueTotal] = useState(0)
  const [queueIndex, setQueueIndex] = useState(0)
  const [current, setCurrent] = useState<PersonRatingImage | null>(null)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const [ratedCount, setRatedCount] = useState(0)
  const [error, setError] = useState('')
  const [finished, setFinished] = useState(false)
  /** 删除原因弹层（移入垃圾桶前必选，与 Web 端一致） */
  const [reasonOpen, setReasonOpen] = useState(false)
  const [trashTargetId, setTrashTargetId] = useState<string | null>(null)

  // 异步流程里要读最新值：state 的 ref 镜像（避免闭包拿到旧值）
  const queueRef = useRef<BloggerRatingPriorityItem[]>([])
  const queueIndexRef = useRef(0)
  const currentRef = useRef<PersonRatingImage | null>(null)
  const errorRef = useRef('')
  const savingRef = useRef(false)
  const deletingRef = useRef(false)
  const queueLoadingRef = useRef(false)
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const mountedRef = useRef(true)

  const updateQueue = useCallback((next: BloggerRatingPriorityItem[]) => {
    queueRef.current = next
    setQueue(next)
  }, [])
  const updateIndex = useCallback((next: number) => {
    queueIndexRef.current = next
    setQueueIndex(next)
  }, [])
  const updateCurrent = useCallback((next: PersonRatingImage | null) => {
    currentRef.current = next
    setCurrent(next)
  }, [])
  const updateError = useCallback((next: string) => {
    errorRef.current = next
    setError(next)
  }, [])

  const clearNextTimer = useCallback(() => {
    if (timerRef.current) {
      clearTimeout(timerRef.current)
      timerRef.current = null
    }
  }, [])

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      clearNextTimer()
    }
  }, [clearNextTimer])

  /** 抽当前博主的一张未评分图片；抽不到（已评完）返回 false，由调用方决定是否切下一位 */
  const loadCurrentImage = useCallback(async (): Promise<boolean> => {
    const blogger = queueRef.current[queueIndexRef.current] ?? null
    if (!blogger) {
      updateCurrent(null)
      return false
    }
    setLoading(true)
    updateError('')
    try {
      const data = await fetchBloggerRandomUnratedImage(blogger.blogger_id)
      if (!mountedRef.current) return false
      const picked = data.items?.[0] ?? null
      updateCurrent(picked)
      return picked !== null
    } catch (e) {
      // 失败要显式报错，不能静默当成「评完了」把用户带到下一位
      if (mountedRef.current) updateError(apiErrorMessage(e, '加载待评分图片失败'))
      updateCurrent(null)
      return false
    } finally {
      if (mountedRef.current) setLoading(false)
    }
  }, [updateCurrent, updateError])

  /** 切下一位还有未评分图片的博主；队列走完置 finished */
  const advanceToNextBlogger = useCallback(async (): Promise<void> => {
    clearNextTimer()
    const q = queueRef.current
    let next = queueIndexRef.current + 1
    // 跳过本地统计里已经评完的博主（评分/删除后 unrated_count 会变 0）
    for (;;) {
      while (next < q.length && (q[next]?.unrated_count ?? 0) <= 0) next += 1
      if (next >= q.length) {
        updateIndex(q.length)
        updateCurrent(null)
        if (mountedRef.current) setFinished(true)
        return
      }
      updateIndex(next)
      if (mountedRef.current) setFinished(false)
      const ok = await loadCurrentImage()
      // 抽不到图片且没有报错 = 这位博主的未评分图片其实已评完，继续往后找
      if (ok || errorRef.current) return
      next += 1
    }
  }, [clearNextTimer, loadCurrentImage, updateCurrent, updateIndex])

  /** 评分自动换下一张：当前博主评完则切下一位 */
  const afterRatedAdvance = useCallback(async (): Promise<void> => {
    clearNextTimer()
    const blogger = queueRef.current[queueIndexRef.current] ?? null
    if (!blogger) return
    if (blogger.unrated_count <= 0) {
      await advanceToNextBlogger()
      return
    }
    const ok = await loadCurrentImage()
    if (!ok && !errorRef.current) await advanceToNextBlogger()
  }, [clearNextTimer, advanceToNextBlogger, loadCurrentImage])

  const scheduleAdvance = useCallback(() => {
    clearNextTimer()
    timerRef.current = setTimeout(() => {
      timerRef.current = null
      void afterRatedAdvance()
    }, NEXT_DELAY_MS)
  }, [clearNextTimer, afterRatedAdvance])

  /** 加载优先队列并抽第一张图 */
  const loadQueue = useCallback(async (): Promise<void> => {
    if (queueLoadingRef.current) return
    queueLoadingRef.current = true
    setLoading(true)
    updateError('')
    setFinished(false)
    setRatedCount(0)
    updateIndex(0)
    try {
      const data = await fetchBloggerRatingPriority(1000)
      if (!mountedRef.current) return
      const sorted = sortPriorityQueue(data.items)
      updateQueue(sorted)
      setQueueTotal(Math.max(data.total, sorted.length))
      if (sorted.length === 0) {
        updateCurrent(null)
        setFinished(true)
        return
      }
      const ok = await loadCurrentImage()
      if (!ok && !errorRef.current) await advanceToNextBlogger()
    } catch (e) {
      if (!mountedRef.current) return
      // 队列加载失败：明确报错并保留空队列，不显示「已评完」误导用户
      updateError(apiErrorMessage(e, '加载人物评分队列失败'))
      updateQueue([])
      updateCurrent(null)
    } finally {
      queueLoadingRef.current = false
      if (mountedRef.current) setLoading(false)
    }
  }, [updateError, updateIndex, updateQueue, updateCurrent, loadCurrentImage, advanceToNextBlogger])

  useEffect(() => {
    void loadQueue()
  }, [loadQueue])

  /** 换一张：同一博主再随机抽一张未评分图片 */
  const nextImage = useCallback(async () => {
    if (savingRef.current || deletingRef.current) return
    clearNextTimer()
    const ok = await loadCurrentImage()
    if (!ok && !errorRef.current) await advanceToNextBlogger()
  }, [clearNextTimer, loadCurrentImage, advanceToNextBlogger])

  /** 换一位博主：跳过当前博主，直接处理下一位 */
  const nextBlogger = useCallback(async () => {
    if (savingRef.current || deletingRef.current) return
    await advanceToNextBlogger()
  }, [advanceToNextBlogger])

  const handleRate = useCallback(
    async (value: number) => {
      const row = currentRef.current
      // 评分成功后 500ms 自动换图定时器未触发前不允许再点星：同一张图重复提交会重复计数
      if (!row || savingRef.current || deletingRef.current || timerRef.current) return
      savingRef.current = true
      if (mountedRef.current) setSaving(true)
      try {
        await rateInspiration(row.inspiration_id, value)
        if (!mountedRef.current) return
        updateCurrent({ ...row, rating: value })
        const idx = queueIndexRef.current
        const q = queueRef.current
        const blogger = q[idx]
        if (value > 0) {
          setRatedCount((count) => count + 1)
          if (blogger) {
            const nextQ = [...q]
            nextQ[idx] = withRatingApplied(blogger, value)
            updateQueue(nextQ)
          }
          successFeedback()
          // 评完延迟换下一张（与 Web 端一致；value=0 清除评分时不自动前进）
          scheduleAdvance()
        }
      } catch (e) {
        warningFeedback()
        Alert.alert('打星失败', apiErrorMessage(e, '评分没有更新成功，请检查网络后重试'))
      } finally {
        savingRef.current = false
        if (mountedRef.current) setSaving(false)
      }
    },
    [updateCurrent, updateQueue, scheduleAdvance],
  )

  const openTrash = useCallback(() => {
    const id = currentRef.current?.inspiration_id
    if (!id || savingRef.current || deletingRef.current) return
    // 刚评完还没自动换图时打开删除弹层：先取消换图定时器，避免弹层开着时后台换图/换博主
    clearNextTimer()
    setTrashTargetId(id)
    setReasonOpen(true)
  }, [clearNextTimer])

  /** 选了原因后移入垃圾桶：成功后本地统计减一，并抽下一张/切下一位 */
  const confirmTrash = useCallback(
    async (reason: TrashReason) => {
      setReasonOpen(false)
      const id = trashTargetId
      setTrashTargetId(null)
      if (!id || deletingRef.current || savingRef.current) return
      deletingRef.current = true
      if (mountedRef.current) setDeleting(true)
      clearNextTimer()
      try {
        await trashInspiration(id, reason)
        if (!mountedRef.current) return
        successFeedback()
        // 素材库 store 里还留着这条，刷新一下（回素材库时不显示已删素材）
        void fetchInspirations()
        // 刚点过星（rating>0）的图又被移入垃圾桶：未评数不能再减一次（评分时已减过）
        const wasRated = (currentRef.current?.rating ?? 0) > 0
        updateCurrent(null)
        const idx = queueIndexRef.current
        const q = queueRef.current
        const blogger = q[idx]
        if (blogger) {
          const nextQ = [...q]
          nextQ[idx] = withImageRemoved(blogger, wasRated)
          updateQueue(nextQ)
        }
        const updated = queueRef.current[idx]
        if (!updated || updated.unrated_count <= 0) {
          await advanceToNextBlogger()
        } else {
          const ok = await loadCurrentImage()
          if (!ok && !errorRef.current) await advanceToNextBlogger()
        }
      } catch (e) {
        Alert.alert('操作失败', apiErrorMessage(e, '移入垃圾桶失败，请稍后重试'))
      } finally {
        deletingRef.current = false
        if (mountedRef.current) setDeleting(false)
      }
    },
    [
      trashTargetId,
      clearNextTimer,
      updateCurrent,
      updateQueue,
      advanceToNextBlogger,
      loadCurrentImage,
      fetchInspirations,
    ],
  )

  const currentBlogger = queue[queueIndex] ?? null
  const hasNextBlogger = queueIndex + 1 < queue.length
  const queuePosition =
    queue.length > 0 ? `${Math.min(queueIndex + 1, queue.length)}/${queue.length}` : ''
  const hint = queueHint(queueTotal, queue.length)
  const emptyText =
    queue.length === 0
      ? '还没有需要评分的博主：等出现带未评分图片的穿搭博主后再来'
      : '本轮优先队列的未评分图片都评完了，稍后随新素材/新博主更新'

  return (
    <View style={styles.container}>
      <View style={styles.topbar}>
        <AppText variant="caption" color="textTertiary" tabularNums>
          本次已评 {ratedCount} 张
        </AppText>
        {currentBlogger ? (
          <AppText
            variant="caption"
            color="textTertiary"
            tabularNums
            numberOfLines={1}
            style={styles.flex}
          >
            队列 {queuePosition}
            {hint ? ` · ${hint}` : ''}
          </AppText>
        ) : null}
      </View>

      {error && currentBlogger && current ? (
        <AppText variant="caption" color="dangerText" style={styles.errorHint}>
          {error}
        </AppText>
      ) : null}

      {!currentBlogger ? (
        loading ? (
          <View style={styles.center}>
            <ActivityIndicator color={theme.color.brandFill} />
            <AppText variant="caption" color="textTertiary">
              正在加载人物优先队列…
            </AppText>
          </View>
        ) : error ? (
          <ErrorState
            testID="person-rate-error"
            title="人物评分加载失败"
            description={error}
            onRetry={() => void loadQueue()}
          />
        ) : (
          <EmptyState
            icon="people-outline"
            title="没有待评分的博主"
            description={emptyText}
            actionLabel="重新加载"
            onAction={() => void loadQueue()}
          />
        )
      ) : (
        <ScrollView
          contentContainerStyle={[styles.content, { paddingBottom: insets.bottom + 16 }]}
          keyboardShouldPersistTaps="handled"
        >
          {/* 博主动态条 */}
          <View style={styles.bloggerCard}>
            {currentBlogger.avatar_path ? (
              <Image
                source={{ uri: getFileUrl(apiBaseUrl, currentBlogger.avatar_path) }}
                style={styles.avatar}
              />
            ) : (
              <View style={[styles.avatar, styles.avatarEmpty]}>
                <AppText variant="bodySm" color="brandText">
                  {currentBlogger.name.slice(0, 1)}
                </AppText>
              </View>
            )}
            <View style={styles.bloggerMain}>
              <View style={styles.nameRow}>
                <AppText variant="body" numberOfLines={1} style={styles.name}>
                  {currentBlogger.name}
                </AppText>
                <AppText variant="caption" color="textTertiary">
                  {platformLabel(currentBlogger.platform)}
                </AppText>
                {finished ? (
                  <AppText variant="caption" color="brandText">
                    已评完
                  </AppText>
                ) : null}
              </View>
              <View style={styles.metaRow}>
                <AppText variant="caption" color="textTertiary" tabularNums>
                  图片 {currentBlogger.image_count}
                </AppText>
                <AppText variant="caption" color="textTertiary" tabularNums>
                  已评 {currentBlogger.rated_count}
                </AppText>
                <AppText variant="caption" color="textTertiary" tabularNums>
                  未评 {currentBlogger.unrated_count}
                </AppText>
                <AppText variant="caption" color="textTertiary" tabularNums>
                  覆盖率 {coveragePercent(currentBlogger.coverage)}
                </AppText>
                <AppText variant="caption" color="textTertiary" tabularNums>
                  均分 {averageText(currentBlogger)}
                </AppText>
              </View>
            </View>
          </View>

          {current ? (
            <>
              <View style={styles.stage}>
                <Image
                  source={{ uri: getFileUrl(apiBaseUrl, current.file_path) }}
                  style={styles.image}
                  contentFit="contain"
                />
                {loading ? (
                  <View style={styles.stageLoading}>
                    <ActivityIndicator color={theme.color.brandFill} />
                  </View>
                ) : null}
              </View>
              <View style={styles.metaLine}>
                <AppText
                  variant="caption"
                  color="textTertiary"
                  numberOfLines={1}
                  style={styles.flex}
                >
                  {metaText(current)}
                </AppText>
                <AppText variant="caption" color="brandText" tabularNums>
                  {ratingLabel(current.rating ?? 0)}
                </AppText>
              </View>
              <View style={styles.starsRow}>
                <StarRating
                  testID="person-rating-stars"
                  value={current.rating ?? 0}
                  onChange={(next) => void handleRate(next)}
                  disabled={saving || deleting}
                  size={32}
                />
              </View>
              <View style={styles.actions}>
                <Button
                  testID="person-rate-next-image"
                  title="换一张"
                  variant="ghost"
                  onPress={() => void nextImage()}
                  disabled={saving || deleting || loading}
                  style={styles.actionBtn}
                />
                <Button
                  testID="person-rate-next-blogger"
                  title="换一位博主"
                  variant="ghost"
                  onPress={() => void nextBlogger()}
                  disabled={!hasNextBlogger || loading || saving || deleting}
                  style={styles.actionBtn}
                />
                <Button
                  testID="person-rate-trash"
                  title="移入垃圾桶"
                  variant="ghost"
                  onPress={openTrash}
                  disabled={saving || deleting || loading}
                  style={styles.actionBtn}
                />
              </View>
              {loading ? (
                <AppText variant="caption" color="textTertiary" style={styles.hint}>
                  正在抽取下一张…
                </AppText>
              ) : null}
            </>
          ) : loading ? (
            <View style={styles.waiting}>
              <ActivityIndicator color={theme.color.brandFill} />
              <AppText variant="caption" color="textTertiary">
                正在抽取 {currentBlogger.name} 的下一张未评分图片…
              </AppText>
            </View>
          ) : error ? (
            /* 抽图失败：给出错误与重试入口（旧逻辑会一直停在等待文案上，点无可点） */
            <View style={styles.waiting}>
              <AppText variant="caption" color="dangerText" style={styles.hint}>
                {error}
              </AppText>
              <Button
                testID="person-rate-retry-image"
                title="重试"
                variant="secondary"
                onPress={() => void nextImage()}
              />
            </View>
          ) : (
            <View style={styles.waiting}>
              <AppText variant="caption" color="textTertiary">
                正在抽取 {currentBlogger.name} 的下一张未评分图片…
              </AppText>
            </View>
          )}
        </ScrollView>
      )}

      <TrashReasonSheet
        visible={reasonOpen}
        count={1}
        onClose={() => {
          setReasonOpen(false)
          setTrashTargetId(null)
        }}
        onConfirm={(reason) => void confirmTrash(reason)}
      />
    </View>
  )
}

const makeStyles = (t: Theme) =>
  StyleSheet.create({
    container: { flex: 1, backgroundColor: t.color.bgPage },
    flex: { flex: 1 },
    topbar: {
      flexDirection: 'row',
      alignItems: 'center',
      justifyContent: 'space-between',
      gap: t.space.sm,
      paddingHorizontal: t.space.lg,
      paddingVertical: t.space.sm,
    },
    errorHint: { paddingHorizontal: t.space.lg, paddingBottom: t.space.xs },
    center: {
      flex: 1,
      alignItems: 'center',
      justifyContent: 'center',
      gap: t.space.sm,
      padding: t.space.xl,
    },
    content: { paddingHorizontal: t.space.lg, gap: t.space.sm },
    bloggerCard: {
      flexDirection: 'row',
      alignItems: 'center',
      gap: t.space.md,
      padding: t.space.md,
      borderRadius: t.radius.card,
      borderWidth: StyleSheet.hairlineWidth,
      borderColor: t.color.divider,
      backgroundColor: t.color.bgSurface,
    },
    avatar: {
      width: 44,
      height: 44,
      borderRadius: t.radius.pill,
      backgroundColor: t.color.bgSubtle,
    },
    avatarEmpty: { alignItems: 'center', justifyContent: 'center' },
    bloggerMain: { flex: 1, gap: 4 },
    nameRow: { flexDirection: 'row', alignItems: 'center', gap: t.space.sm },
    name: { flexShrink: 1 },
    metaRow: { flexDirection: 'row', flexWrap: 'wrap', gap: t.space.sm },
    stage: {
      minHeight: 300,
      borderRadius: t.radius.card,
      backgroundColor: t.color.bgSubtle,
      overflow: 'hidden',
    },
    image: { width: '100%', height: 300 },
    stageLoading: {
      position: 'absolute',
      top: 0,
      left: 0,
      right: 0,
      bottom: 0,
      alignItems: 'center',
      justifyContent: 'center',
      backgroundColor: t.color.scrim,
    },
    metaLine: { flexDirection: 'row', alignItems: 'center', gap: t.space.sm },
    starsRow: { alignItems: 'center', paddingVertical: t.space.xs },
    actions: { flexDirection: 'row', gap: t.space.sm },
    actionBtn: { flex: 1 },
    hint: { textAlign: 'center' },
    waiting: { paddingVertical: t.space.xxl, alignItems: 'center', gap: t.space.sm },
  })
