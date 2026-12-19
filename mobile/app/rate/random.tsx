/** 随机评分：随机抽素材 → 五星打分（点星即提交）→ 自动下一张；可跳过或移入垃圾桶。
 *
 * 为什么做这个模式：手机上「翻素材 + 打星」是高频动作，逐张进详情页太慢；
 * 一屏一张 + 星级 + 下一张，和 Web 端的随机评分页（RandomRatingView）对齐。
 *
 * 抽随机用后端 `sort=random`（一次抽 5 张避开当前这张），不做本地随机——本地随机依赖
 * 已加载的列表，筛选/分页后容易重复。
 */

import { useCallback, useEffect, useRef, useState } from 'react'
import { ActivityIndicator, Alert, Pressable, StyleSheet, View } from 'react-native'
import { Image } from 'expo-image'
import { useSafeAreaInsets } from 'react-native-safe-area-context'
import AppText from '../../components/ui/AppText'
import Button from '../../components/ui/Button'
import EmptyState from '../../components/ui/EmptyState'
import ErrorState from '../../components/ui/ErrorState'
import StarRating from '../../components/ui/StarRating'
import { SkeletonBlock } from '../../components/ui/Skeleton'
import { fetchInspirationPage, getFileUrl, rateInspiration, trashInspiration } from '../../services/api'
import type { Inspiration } from '../../services/api'
import { useInspirationStore } from '../../hooks/useInspirations'
import { useStyles, useTheme } from '../../hooks/useTheme'
import { ratingLabel } from '../../utils/rating'
import { sourceLabel } from '../../utils/sourceLabel'
import { successFeedback, warningFeedback } from '../../utils/haptics'
import type { Theme } from '../../constants/theme'

/** 一次抽几张（避开当前这张，避免点完一张又抽到同一张） */
const PICK_POOL_SIZE = 5

export default function RandomRatingScreen() {
  const theme = useTheme()
  const styles = useStyles(makeStyles)
  const insets = useSafeAreaInsets()
  const apiBaseUrl = useInspirationStore((s) => s.apiBaseUrl)
  const fetchInspirations = useInspirationStore((s) => s.fetchInspirations)

  const [item, setItem] = useState<Inspiration | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  /** 本次会话已评次数（给用户一个「还在往前走」的反馈） */
  const [ratedCount, setRatedCount] = useState(0)
  /** 提交评分中（禁连点） */
  const [saving, setSaving] = useState(false)
  /** 当前素材 id（避开重复抽到同一张） */
  const currentIdRef = useRef<string | null>(null)
  /** 抽下一张在飞：防连点 / 点图片在加载中重复发请求 */
  const inFlightRef = useRef(false)

  const loadNext = useCallback(async () => {
    if (inFlightRef.current) return
    inFlightRef.current = true
    setLoading(true)
    setError('')
    try {
      const data = await fetchInspirationPage(1, PICK_POOL_SIZE, {}, 'random')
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
      setError('抽素材失败，请检查网络或后端服务')
    } finally {
      inFlightRef.current = false
      setLoading(false)
    }
  }, [])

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

  const confirmTrash = () => {
    if (!item) return
    Alert.alert('移入垃圾桶', '素材会移入垃圾桶（可恢复），确定吗？', [
      { text: '取消', style: 'cancel' },
      {
        text: '移入',
        style: 'destructive',
        onPress: async () => {
          try {
            await trashInspiration(item.id)
            successFeedback()
            // 素材库 store 里还留着这条，刷新一下（回素材库时不显示已删素材）
            void fetchInspirations()
            await loadNext()
          } catch {
            Alert.alert('操作失败', '移入垃圾桶失败，请稍后重试')
          }
        },
      },
    ])
  }

  if (loading && !item && !error) {
    return (
      <View style={styles.container}>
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
        <EmptyState
          icon="star-outline"
          title="没有可评分的素材"
          description="素材库还是空的，先去采集或上传一些穿搭图片吧"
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

  return (
    <View style={styles.container}>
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
        {isVideo ? (
          <View style={styles.videoBadge}>
            <AppText variant="caption" color="textOnMedia">
              视频
            </AppText>
          </View>
        ) : null}
      </Pressable>

      <View style={[styles.panel, { paddingBottom: insets.bottom + 12 }]}>
        <View style={styles.infoRow}>
          <AppText variant="body" numberOfLines={1} style={styles.source}>
            {sourceLabel(item.source_type)}
          </AppText>
          <AppText variant="body" color="brandText" tabularNums>
            {ratingLabel(item.rating)}
          </AppText>
        </View>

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
            onPress={confirmTrash}
            disabled={saving || loading}
            testID="random-rate-trash"
            style={styles.actionBtn}
          />
        </View>
      </View>
    </View>
  )
}

const makeStyles = (t: Theme) =>
  StyleSheet.create({
    container: { flex: 1, backgroundColor: t.color.bgPage },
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
    videoBadge: {
      position: 'absolute',
      top: t.space.sm,
      left: t.space.sm,
      paddingHorizontal: t.space.sm,
      paddingVertical: 2,
      borderRadius: t.radius.pill,
      backgroundColor: t.color.scrim,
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
