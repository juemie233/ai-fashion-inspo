/** 视频关键帧（详情页）：关键帧横条 + 选中帧标签 + 最近分析摘要。
 *
 * 接口 GET /api/files/keyframes/{id}（与 web 端 VideoKeyframes.vue 同一契约）：
 * 首次访问后端会懒提取帧，可能慢——给加载态与「重试」；失败不阻塞播放器。
 */

import { useEffect, useState } from 'react'
import { ActivityIndicator, Pressable, ScrollView, StyleSheet, View } from 'react-native'
import { Image } from 'expo-image'
import AppText from './ui/AppText'
import Button from './ui/Button'
import { fetchKeyframes, type KeyframeItem, type KeyframesOut } from '../services/api'
import { tagCategoryLabel } from '../constants/labels'
import { useInspirationStore } from '../hooks/useInspirations'
import { useStyles, useTheme } from '../hooks/useTheme'
import type { Theme } from '../constants/theme'

interface Props {
  inspirationId: string
}

/** 秒 → m:ss（空值给 —） */
function formatSeconds(seconds: number | null | undefined): string {
  if (typeof seconds !== 'number' || !Number.isFinite(seconds) || seconds < 0) return '—'
  const total = Math.floor(seconds)
  const m = Math.floor(total / 60)
  const s = total % 60
  return `${m}:${String(s).padStart(2, '0')}`
}

export default function VideoKeyframesSection({ inspirationId }: Props) {
  const theme = useTheme()
  const styles = useStyles(makeStyles)
  const apiBaseUrl = useInspirationStore((s) => s.apiBaseUrl)

  const [data, setData] = useState<KeyframesOut | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [retryKey, setRetryKey] = useState(0)
  const [activeIndex, setActiveIndex] = useState(0)

  useEffect(() => {
    let alive = true
    setLoading(true)
    setError('')
    void (async () => {
      try {
        const res = await fetchKeyframes(inspirationId)
        if (!alive) return
        setData(res)
        setActiveIndex(0)
      } catch {
        if (alive) setError('关键帧加载失败')
      } finally {
        if (alive) setLoading(false)
      }
    })()
    return () => {
      alive = false
    }
  }, [inspirationId, retryKey])

  const items: KeyframeItem[] = data?.items ?? []
  const activeFrame = items[activeIndex] ?? null
  const analysis = data?.analysis ?? null

  return (
    <View style={styles.wrap} testID="keyframes-section">
      <AppText variant="bodySm" color="textSecondary">
        关键帧
      </AppText>

      {loading ? (
        <View style={styles.row}>
          <ActivityIndicator color={theme.color.brandFill} />
          <AppText variant="caption" color="textTertiary">
            加载关键帧…
          </AppText>
        </View>
      ) : error ? (
        <View style={styles.row}>
          <AppText variant="caption" color="dangerText">
            {error}
          </AppText>
          <Button
            testID="keyframes-retry"
            title="重试"
            variant="secondary"
            onPress={() => setRetryKey((k) => k + 1)}
          />
        </View>
      ) : items.length === 0 ? (
        <AppText variant="caption" color="textTertiary">
          暂无关键帧
        </AppText>
      ) : (
        <>
          <ScrollView
            horizontal
            showsHorizontalScrollIndicator={false}
            contentContainerStyle={styles.strip}
          >
            {items.map((frame, index) => {
              const active = index === activeIndex
              return (
                <Pressable
                  key={`${frame.name}-${index}`}
                  testID={`keyframe-${index}`}
                  onPress={() => setActiveIndex(index)}
                  accessibilityRole="button"
                  accessibilityLabel={`第 ${index + 1} 帧，${formatSeconds(frame.timestamp_seconds)}`}
                  style={styles.item}
                >
                  <Image
                    source={{ uri: `${apiBaseUrl}${frame.url}` }}
                    style={[styles.frame, active && styles.frameActive]}
                    contentFit="cover"
                  />
                  <View style={styles.metaRow}>
                    <AppText variant="caption" color="textTertiary" tabularNums>
                      {formatSeconds(frame.timestamp_seconds)}
                    </AppText>
                    {frame.in_analysis ? (
                      <View
                        style={[
                          styles.dot,
                          frame.analysis_status === 'failed' ? styles.dotFailed : styles.dotOk,
                        ]}
                      />
                    ) : null}
                  </View>
                </Pressable>
              )
            })}
          </ScrollView>

          {activeFrame ? (
            activeFrame.error ? (
              <AppText variant="caption" color="dangerText">
                这一帧分析失败：{activeFrame.error}
              </AppText>
            ) : (activeFrame.tags ?? []).length > 0 ? (
              <View style={styles.tags}>
                {(activeFrame.tags ?? []).map((tag) => (
                  <View key={`${tag.category}-${tag.name}`} style={styles.tagChip}>
                    <AppText variant="caption" color="textTertiary">
                      {tagCategoryLabel(tag.category)} ·
                    </AppText>
                    <AppText variant="caption">{tag.name}</AppText>
                    <AppText variant="caption" color="textTertiary" tabularNums>
                      {' '}
                      {Math.round(tag.confidence * 100)}%
                    </AppText>
                  </View>
                ))}
              </View>
            ) : (
              <AppText variant="caption" color="textTertiary">
                {analysis ? '这一帧没有标签' : '这个视频还没有做帧级分析'}
              </AppText>
            )
          ) : null}

          {analysis ? (
            <AppText variant="caption" color="textTertiary">
              最近分析：{analysis.model_name} · {analysis.frame_count} 帧（成功{' '}
              {analysis.success_count} / 失败 {analysis.failed_count}）
            </AppText>
          ) : null}
        </>
      )}
    </View>
  )
}

const makeStyles = (t: Theme) =>
  StyleSheet.create({
    wrap: { gap: t.space.xs, marginTop: t.space.xs },
    row: { flexDirection: 'row', alignItems: 'center', gap: t.space.sm },
    strip: { gap: t.space.xs, paddingVertical: t.space.xs },
    item: { width: 72, gap: 2 },
    frame: {
      width: 72,
      height: 96,
      borderRadius: t.radius.card,
      backgroundColor: t.color.bgSubtle,
      borderWidth: 2,
      borderColor: 'transparent',
    },
    frameActive: { borderColor: t.color.brandFill },
    metaRow: { flexDirection: 'row', alignItems: 'center', gap: 4 },
    dot: { width: 6, height: 6, borderRadius: t.radius.pill },
    dotOk: { backgroundColor: t.color.successText },
    dotFailed: { backgroundColor: t.color.dangerText },
    tags: { flexDirection: 'row', flexWrap: 'wrap', gap: t.space.xs },
    tagChip: {
      flexDirection: 'row',
      alignItems: 'center',
      paddingHorizontal: t.space.sm,
      paddingVertical: 2,
      borderRadius: t.radius.pill,
      backgroundColor: t.color.bgSubtle,
    },
  })
