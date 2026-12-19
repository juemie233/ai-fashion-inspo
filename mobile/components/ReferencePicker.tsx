/** 选参考图弹层（i2i 参考图改款用）：素材库图片分页网格多选，上限 = 档位 max_refs。
 *
 * 只列图片素材（视频不能当参考图）；到底自动停；到上限后再点未选中的不生效
 * （标题显示 已选/上限，用户能看到原因）。
 */

import { useCallback, useEffect, useRef, useState } from 'react'
import { ActivityIndicator, FlatList, Pressable, StyleSheet, View } from 'react-native'
import { Image } from 'expo-image'
import BottomSheet from './ui/BottomSheet'
import AppText from './ui/AppText'
import Button from './ui/Button'
import Icon from './Icon'
import { fetchInspirationPage, getFileUrl, type Inspiration } from '../services/api'
import { useInspirationStore } from '../hooks/useInspirations'
import { useStyles, useTheme } from '../hooks/useTheme'
import type { Theme } from '../constants/theme'

const PAGE_SIZE = 30

interface Props {
  visible: boolean
  /** 已选素材 id（打开时回显） */
  selected: string[]
  /** 最多可选几张（档位 max_refs） */
  maxRefs: number
  onClose: () => void
  /** 确定：回传选中的 id 与缩略图地址（表单侧展示用） */
  onConfirm: (ids: string[], thumbs: Record<string, string>) => void
}

export default function ReferencePicker({
  visible,
  selected,
  maxRefs,
  onClose,
  onConfirm,
}: Props) {
  const theme = useTheme()
  const styles = useStyles(makeStyles)
  const apiBaseUrl = useInspirationStore((s) => s.apiBaseUrl)

  const [items, setItems] = useState<Inspiration[]>([])
  const [loading, setLoading] = useState(false)
  const [loadingMore, setLoadingMore] = useState(false)
  const [page, setPage] = useState(1)
  const [total, setTotal] = useState(0)
  const [error, setError] = useState('')
  const [picked, setPicked] = useState<string[]>([])
  /** 已选素材的缩略图地址（id → url） */
  const thumbsRef = useRef<Record<string, string>>({})

  /** 拉第一页（打开弹层与「重试」共用） */
  const loadFirst = useCallback(async () => {
    setError('')
    setLoading(true)
    try {
      const data = await fetchInspirationPage(1, PAGE_SIZE, {}, 'newest')
      const list = (data.items ?? []).filter(
        (x) => x && x.id && x.media_type !== 'video',
      )
      setItems(list)
      setTotal(Number(data.total ?? list.length))
      setPage(1)
    } catch {
      setError('加载素材失败，请检查网络后重试')
    } finally {
      setLoading(false)
    }
  }, [])

  // 打开时：回显已选 + 重新拉第一页（素材可能有变动）
  useEffect(() => {
    if (!visible) return
    setPicked(selected)
    void loadFirst()
    // 只在「打开」时初始化；selected 后续由外部控制
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [visible])

  const loadMore = async () => {
    if (loading || loadingMore || items.length >= total) return
    setLoadingMore(true)
    try {
      const next = page + 1
      const data = await fetchInspirationPage(next, PAGE_SIZE, {}, 'newest')
      const list = (data.items ?? []).filter(
        (x) => x && x.id && x.media_type !== 'video',
      )
      setItems((prev) => {
        const seen = new Set(prev.map((x) => x.id))
        return [...prev, ...list.filter((x) => !seen.has(x.id))]
      })
      setTotal(Number(data.total ?? total))
      setPage(next)
    } catch {
      // 加载更多失败：保留已有内容，下次触底再试
    } finally {
      setLoadingMore(false)
    }
  }

  const toggle = (item: Inspiration) => {
    setPicked((prev) => {
      if (prev.includes(item.id)) return prev.filter((x) => x !== item.id)
      if (prev.length >= maxRefs) return prev
      thumbsRef.current[item.id] = getFileUrl(
        apiBaseUrl,
        item.thumbnail_path || item.file_path,
      )
      return [...prev, item.id]
    })
  }

  const handleConfirm = () => {
    if (picked.length === 0) return
    const thumbs: Record<string, string> = {}
    for (const id of picked) {
      const url = thumbsRef.current[id]
      if (url) thumbs[id] = url
    }
    onConfirm(picked, thumbs)
  }

  return (
    <BottomSheet
      visible={visible}
      title={`选参考图（${picked.length}/${maxRefs}）`}
      onClose={onClose}
      testID="ref-picker"
      footer={
        <>
          <Button title="取消" variant="secondary" onPress={onClose} />
          <Button
            testID="ref-confirm"
            title={picked.length > 0 ? `确定（${picked.length} 张）` : '请先选参考图'}
            onPress={handleConfirm}
            disabled={picked.length === 0}
          />
        </>
      }
    >
      {loading ? (
        <View style={styles.center}>
          <ActivityIndicator color={theme.color.brandFill} />
        </View>
      ) : error ? (
        <View style={styles.center}>
          <AppText variant="bodySm" color="dangerText">
            {error}
          </AppText>
          <Button
            testID="ref-retry"
            title="重试"
            variant="secondary"
            onPress={() => void loadFirst()}
            style={styles.retryBtn}
          />
        </View>
      ) : (
        <FlatList
          data={items}
          keyExtractor={(item) => item.id}
          numColumns={3}
          columnWrapperStyle={styles.row}
          contentContainerStyle={styles.list}
          onEndReached={() => void loadMore()}
          onEndReachedThreshold={0.4}
          ListHeaderComponent={
            picked.length >= maxRefs ? (
              <AppText variant="caption" color="warningText" style={styles.footerText}>
                已选满 {maxRefs} 张，取消一张再选其他
              </AppText>
            ) : null
          }
          renderItem={({ item }) => {
            const active = picked.includes(item.id)
            return (
              <Pressable
                testID={`ref-item-${item.id}`}
                onPress={() => toggle(item)}
                accessibilityRole="checkbox"
                accessibilityState={{ checked: active }}
                accessibilityLabel={`参考图 ${item.id}`}
                style={styles.cell}
              >
                <Image
                  source={{
                    uri: getFileUrl(apiBaseUrl, item.thumbnail_path || item.file_path),
                  }}
                  style={styles.thumb}
                  contentFit="cover"
                />
                {active ? (
                  <View style={styles.check}>
                    <Icon
                      name="checkmark-circle"
                      size={theme.icon.md}
                      color={theme.color.brandText}
                    />
                  </View>
                ) : null}
              </Pressable>
            )
          }}
          ListFooterComponent={
            loadingMore ? (
              <ActivityIndicator style={styles.footer} color={theme.color.brandFill} />
            ) : items.length > 0 && items.length >= total ? (
              <AppText variant="caption" color="textTertiary" style={styles.footerText}>
                已到底 · 共 {items.length} 张
              </AppText>
            ) : null
          }
          ListEmptyComponent={
            <AppText variant="bodySm" color="textTertiary" style={styles.footerText}>
              素材库里没有可用作参考的图片
            </AppText>
          }
        />
      )}
    </BottomSheet>
  )
}

const makeStyles = (t: Theme) =>
  StyleSheet.create({
    list: { padding: t.space.sm, gap: t.space.xs },
    row: { gap: t.space.xs },
    cell: {
      flex: 1,
      aspectRatio: 1,
      borderRadius: t.radius.card,
      overflow: 'hidden',
      backgroundColor: t.color.bgSubtle,
    },
    thumb: { width: '100%', height: '100%' },
    check: {
      position: 'absolute',
      top: 4,
      right: 4,
      borderRadius: t.radius.pill,
      backgroundColor: t.color.bgSurface,
    },
    center: { padding: t.space.xl, alignItems: 'center' },
    retryBtn: { marginTop: t.space.sm },
    footer: { padding: t.space.md },
    footerText: { textAlign: 'center', padding: t.space.md },
  })
