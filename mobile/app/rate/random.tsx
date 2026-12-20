/** 随机评分：随机抽素材 → 五星打分（点星即提交）→ 自动下一张；可跳过或移入垃圾桶。
 *
 * 为什么做这个模式：手机上「翻素材 + 打星」是高频动作，逐张进详情页太慢；
 * 一屏一张 + 星级 + 下一张，和 Web 端的随机评分页（RandomRatingView）对齐。
 *
 * 抽随机用后端 `sort=random`（一次抽 5 张避开当前这张），不做本地随机——本地随机依赖
 * 已加载的列表，筛选/分页后容易重复。
 */

import { useCallback, useEffect, useRef, useState } from 'react'
import {
  ActivityIndicator,
  Alert,
  Pressable,
  ScrollView,
  StyleSheet,
  useWindowDimensions,
  View,
} from 'react-native'
import { Image } from 'expo-image'
import { useSafeAreaInsets } from 'react-native-safe-area-context'
import AppText from '../../components/ui/AppText'
import Button from '../../components/ui/Button'
import EmptyState from '../../components/ui/EmptyState'
import ErrorState from '../../components/ui/ErrorState'
import StarRating from '../../components/ui/StarRating'
import Chip from '../../components/ui/Chip'
import TrashReasonSheet from '../../components/TrashReasonSheet'
import VideoPlayer from '../../components/VideoPlayer'
import { SkeletonBlock } from '../../components/ui/Skeleton'
import { fetchInspirationPage, getFileUrl, rateInspiration, trashInspiration } from '../../services/api'
import type { Inspiration, TrashReason } from '../../services/api'
import { useInspirationStore } from '../../hooks/useInspirations'
import { useStyles, useTheme } from '../../hooks/useTheme'
import { ratingLabel } from '../../utils/rating'
import { sourceLabel } from '../../utils/sourceLabel'
import { successFeedback, warningFeedback } from '../../utils/haptics'
import type { Theme } from '../../constants/theme'

/** 一次抽几张（避开当前这张，避免点完一张又抽到同一张） */
const PICK_POOL_SIZE = 5

/** 评分范围：混合（图片+视频）/ 只评分图片 / 只评分视频 */
type RateKind = 'mixed' | 'image' | 'video'
const KIND_OPTIONS: { key: RateKind; label: string }[] = [
  { key: 'mixed', label: '混合评分' },
  { key: 'image', label: '只评分图片' },
  { key: 'video', label: '只评分视频' },
]
/** 后端 /api/inspirations 的 media_type 过滤参数（混合不传） */
function filterForKind(kind: RateKind): { media_type?: 'image' | 'video' } {
  return kind === 'mixed' ? {} : { media_type: kind }
}

export default function RandomRatingScreen() {
  const theme = useTheme()
  const styles = useStyles(makeStyles)
  const insets = useSafeAreaInsets()
  /** 视频按封面比例可能很高（9:16），限制最大高度避免把评分区挤出屏幕 */
  const { height: windowHeight } = useWindowDimensions()
  const videoMaxHeight = Math.max(220, Math.round(windowHeight * 0.42))
  const apiBaseUrl = useInspirationStore((s) => s.apiBaseUrl)
  const fetchInspirations = useInspirationStore((s) => s.fetchInspirations)

  const [item, setItem] = useState<Inspiration | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  /** 本次会话已评次数（给用户一个「还在往前走」的反馈） */
  const [ratedCount, setRatedCount] = useState(0)
  /** 提交评分中（禁连点） */
  const [saving, setSaving] = useState(false)
  /** 删除原因弹层（移入垃圾桶前必选，选项与 Web 端一致） */
  const [reasonOpen, setReasonOpen] = useState(false)
  /** 当前素材 id（避开重复抽到同一张） */
  const currentIdRef = useRef<string | null>(null)
  /** 请求序号：切模式/连点时旧响应直接丢弃（最后发起的请求生效） */
  const seqRef = useRef(0)
  /** 当前评分范围（state 供展示，ref 供异步回调读取最新值） */
  const [kind, setKind] = useState<RateKind>('mixed')
  const kindRef = useRef<RateKind>('mixed')

  const loadNext = useCallback(async () => {
    const seq = ++seqRef.current
    setLoading(true)
    setError('')
    try {
      const data = await fetchInspirationPage(
        1,
        PICK_POOL_SIZE,
        filterForKind(kindRef.current),
        'random',
      )
      // 旧响应（切模式/连点之前发出的）直接丢弃
      if (seq !== seqRef.current) return
      const list = (data.items ?? []).filter((x) => x && x.id)
      if (list.length === 0) {
        currentIdRef.current = null
        setItem(null)
        return
      }
      // 尽量不抽到当前这张（只有一张时只能重复）
      const pool =
        list.length > 1 ? list.filter((x) => x.id !== currentIdRef.current) : list
      const pick = pool[Math.floor(Math.random() * pool.length)] ?? list[0]
      currentIdRef.current = pick.id
      setItem(pick)
    } catch {
      if (seq === seqRef.current) setError('抽素材失败，请检查网络或后端服务')
    } finally {
      if (seq === seqRef.current) setLoading(false)
    }
  }, [])

  /** 切换评分范围：作废在飞请求，清掉当前素材后按新范围重抽 */
  const changeKind = (next: RateKind) => {
    if (next === kind) return
    kindRef.current = next
    setKind(next)
    currentIdRef.current = null
    setItem(null)
    setError('')
    void loadNext()
  }

  useEffect(() => {
    void loadNext()
  }, [loadNext])

  const handleRate = async (rating: number) => {
    if (!item || saving) return
    setSaving(true)
    try {
      await rateInspiration(item.id, rating)
      successFeedback()
      setRatedCount((count) => count + 1)
      setItem((prev) => (prev ? { ...prev, rating } : prev))
      // 评完自动下一张（连续评分效率高；失败时不前进，用户可重试）
      await loadNext()
    } catch {
      warningFeedback()
      Alert.alert('打星失败', '评分没有更新成功，请检查网络后重试')
    } finally {
      setSaving(false)
    }
  }

  /** 移入垃圾桶：先选原因再提交（原因随素材进 trash_reason，与 Web 端一致） */
  const handleTrash = async (reason: TrashReason) => {
    if (!item) return
    try {
      await trashInspiration(item.id, reason)
      successFeedback()
      // 素材库 store 里还留着这条，刷新一下（回素材库时不显示已删素材）
      void fetchInspirations()
      await loadNext()
    } catch {
      Alert.alert('操作失败', '移入垃圾桶失败，请稍后重试')
    }
  }

  /** 评分范围切换（骨架/错误/空态/主界面都显示，切了立刻按新范围重抽） */
  const kindBar = (
    <View style={styles.kindRow}>
      {KIND_OPTIONS.map((option) => (
        <Chip
          key={option.key}
          testID={`rate-kind-${option.key}`}
          label={option.label}
          selected={kind === option.key}
          onPress={() => changeKind(option.key)}
        />
      ))}
    </View>
  )

  if (loading && !item && !error) {
    return (
      <View style={styles.container}>
        {kindBar}
        <View style={styles.stage}>
          <SkeletonBlock style={styles.imageSkeleton} />
        </View>
        <View style={styles.infoRow}>
          <ActivityIndicator color={theme.color.brandFill} />
        </View>
      </View>
    )
  }

  if (error && !item) {
    return (
      <View style={styles.container}>
        {kindBar}
        <ErrorState
          testID="random-rate-error"
          title="抽素材失败"
          description={error}
          onRetry={() => void loadNext()}
        />
      </View>
    )
  }

  if (!item) {
    return (
      <View style={styles.container}>
        {kindBar}
        <EmptyState
          icon="star-outline"
          title="没有可评分的素材"
          description={
            kind === 'video'
              ? '素材库里没有视频素材'
              : kind === 'image'
                ? '素材库里没有图片素材'
                : '素材库还是空的，先去采集或上传一些穿搭图片吧'
          }
          actionLabel="重新抽一张"
          onAction={() => void loadNext()}
        />
      </View>
    )
  }

  const isVideo = item.media_type === 'video'
  const uri = getFileUrl(
    apiBaseUrl,
    isVideo ? item.thumbnail_path || item.file_path : item.file_path,
  )
  // 视频评分时可查看标签（图片评分暂不展示标签）；后端口径可能带脏数据 → 兜底过滤
  const tagNames = isVideo && Array.isArray(item.tags)
    ? Array.from(
        new Set(
          item.tags
            .filter((t) => t && t.tag && t.tag.name)
            .map((t) => String(t.tag.name)),
        ),
      )
    : []

  return (
    <View style={styles.container}>
      {kindBar}
      <View style={styles.topbar}>
        <AppText variant="caption" color="textTertiary" tabularNums>
          已评 {ratedCount} 张
        </AppText>
        <AppText variant="caption" color="textTertiary">
          点星即提交，评完自动下一张
        </AppText>
      </View>

      {error ? (
        <AppText variant="caption" color="dangerText" style={styles.errorHint}>
          {error}
        </AppText>
      ) : null}

      {isVideo ? (
        <View style={styles.videoStage}>
          <VideoPlayer
            key={item.id}
            uri={getFileUrl(apiBaseUrl, item.file_path)}
            posterUri={uri}
            style={{ maxHeight: videoMaxHeight }}
          />
        </View>
      ) : (
        <Pressable
          style={styles.stage}
          onPress={() => void loadNext()}
          accessibilityRole="imagebutton"
          accessibilityLabel="点图片换一张"
        >
          <Image
            key={item.id}
            source={{ uri }}
            style={styles.image}
            contentFit="contain"
            transition={100}
          />
        </Pressable>
      )}

      <View style={[styles.panel, { paddingBottom: insets.bottom + 12 }]}>
        <View style={styles.infoRow}>
          <AppText variant="body" numberOfLines={1} style={styles.source}>
            {sourceLabel(item.source_type)}
          </AppText>
          <AppText variant="body" color="brandText" tabularNums>
            {ratingLabel(item.rating)}
          </AppText>
        </View>

        {/* 视频：可查看标签（图片评分不展示标签） */}
        {isVideo ? (
          <View style={styles.tagsRow}>
            <AppText variant="caption" color="textTertiary">
              标签
            </AppText>
            {tagNames.length > 0 ? (
              <ScrollView
                horizontal
                showsHorizontalScrollIndicator={false}
                style={styles.tagsScroll}
                contentContainerStyle={styles.tagsList}
              >
                {tagNames.map((name) => (
                  <View key={name} style={styles.tagChip}>
                    <AppText variant="caption" color="textSecondary">
                      {name}
                    </AppText>
                  </View>
                ))}
              </ScrollView>
            ) : (
              <AppText variant="caption" color="textTertiary">
                这个视频还没有标签
              </AppText>
            )}
          </View>
        ) : null}

        <View style={styles.starsRow}>
          <StarRating
            testID="random-rating-stars"
            value={item.rating ?? 0}
            onChange={(next) => void handleRate(next)}
            disabled={saving}
            size={32}
          />
        </View>

        <View style={styles.actions}>
          <Button
            title="跳过"
            variant="ghost"
            onPress={() => void loadNext()}
            disabled={saving || loading}
            testID="random-rate-skip"
            style={styles.actionBtn}
          />
          <Button
            title="移入垃圾桶"
            variant="ghost"
            onPress={() => setReasonOpen(true)}
            disabled={saving || loading}
            testID="random-rate-trash"
            style={styles.actionBtn}
          />
        </View>
      </View>

      <TrashReasonSheet
        visible={reasonOpen}
        count={1}
        onClose={() => setReasonOpen(false)}
        onConfirm={(reason) => {
          setReasonOpen(false)
          void handleTrash(reason)
        }}
      />
    </View>
  )
}

const makeStyles = (t: Theme) =>
  StyleSheet.create({
    container: { flex: 1, backgroundColor: t.color.bgPage },
    kindRow: {
      flexDirection: 'row',
      gap: t.space.sm,
      paddingHorizontal: t.space.lg,
      paddingTop: t.space.sm,
    },
    topbar: {
      flexDirection: 'row',
      alignItems: 'center',
      justifyContent: 'space-between',
      paddingHorizontal: t.space.lg,
      paddingVertical: t.space.sm,
    },
    stage: {
      flex: 1,
      marginHorizontal: t.space.md,
      borderRadius: t.radius.card,
      backgroundColor: t.color.bgSubtle,
      overflow: 'hidden',
    },
    image: { flex: 1, width: '100%' },
    imageSkeleton: { flex: 1, borderRadius: t.radius.card },
    errorHint: { textAlign: 'center', paddingHorizontal: t.space.lg, paddingBottom: t.space.xs },
    videoStage: {
      flex: 1,
      marginHorizontal: t.space.md,
      alignItems: 'center',
      justifyContent: 'center',
    },
    tagsRow: {
      flexDirection: 'row',
      alignItems: 'center',
      gap: t.space.sm,
    },
    tagsScroll: { flex: 1 },
    tagsList: { gap: t.space.xs, alignItems: 'center' },
    tagChip: {
      paddingHorizontal: t.space.sm,
      paddingVertical: 2,
      borderRadius: t.radius.pill,
      backgroundColor: t.color.bgSubtle,
    },
    panel: {
      paddingHorizontal: t.space.lg,
      paddingTop: t.space.md,
      gap: t.space.sm,
      backgroundColor: t.color.bgSurface,
    },
    infoRow: {
      flexDirection: 'row',
      alignItems: 'center',
      justifyContent: 'space-between',
      gap: t.space.sm,
      minHeight: 24,
    },
    source: { flex: 1 },
    starsRow: { alignItems: 'center', paddingVertical: t.space.xs },
    actions: { flexDirection: 'row', gap: t.space.sm },
    actionBtn: { flex: 1 },
  })
