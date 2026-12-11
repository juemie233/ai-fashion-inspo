/** 抖音采集（f2）：扫描「我的收藏」下的收藏夹 → 勾选 → 提交后台下载任务。
 *
 * 为什么必须先扫描再下载（与 Web 采集页同一取舍）：
 * 平铺的「我的收藏」会把收藏夹里的作品一起下掉（实测 31 个夹、约 2000 件，里面混着
 * 股票/哲学/历史这类明显不想要的）。所以这里先只读列清单（2~5 秒），让用户勾掉
 * 不要的夹，只下勾选的。
 *
 * 提交后任务在 worker 里跑（下载在电脑上、不是手机），页面只负责跳去任务详情看进度。
 * 错误按 Cookie 失效 / 风控 / 环境问题分类（`utils/f2Errors.ts`），不把原始 traceback 甩给用户。
 */

import { useCallback, useEffect, useState } from 'react'
import { Alert, FlatList, Pressable, StyleSheet, View } from 'react-native'
import { useRouter } from 'expo-router'
import { useSafeAreaInsets } from 'react-native-safe-area-context'
import AppText from '../../components/ui/AppText'
import Button from '../../components/ui/Button'
import EmptyState from '../../components/ui/EmptyState'
import ErrorState from '../../components/ui/ErrorState'
import Icon from '../../components/Icon'
import { SkeletonList } from '../../components/ui/Skeleton'
import {
  fetchF2Collects,
  submitF2CollectionImport,
  type F2CollectFolder,
} from '../../services/api'
import { describeF2Error, type F2ErrorInfo } from '../../utils/f2Errors'
import { successFeedback, warningFeedback } from '../../utils/haptics'
import { useStyles, useTheme } from '../../hooks/useTheme'
import type { Theme } from '../../constants/theme'

export default function F2ScrapeScreen() {
  const router = useRouter()
  const theme = useTheme()
  const styles = useStyles(makeStyles)
  const insets = useSafeAreaInsets()

  const [folders, setFolders] = useState<F2CollectFolder[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<F2ErrorInfo | null>(null)
  /** 勾选的夹 id（用 Set 保证切换是 O(1)） */
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [submitting, setSubmitting] = useState(false)
  /** 错误原文是否展开（默认折叠，避免长 traceback 怼脸） */
  const [showRaw, setShowRaw] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const result = await fetchF2Collects()
      setFolders(result.folders)
      setSelected(new Set())
    } catch (e) {
      setError(describeF2Error(e))
      warningFeedback()
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  const toggleFolder = (id: string) => {
    setSelected((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  const allSelected = folders.length > 0 && selected.size === folders.length
  const selectedWorks = folders
    .filter((f) => selected.has(f.id))
    .reduce((sum, f) => sum + f.total, 0)

  const handleSelectAll = () => {
    if (allSelected) {
      setSelected(new Set())
      return
    }
    // 全选只做「全选」，不自动替用户判断该不该——但给一句提醒（见底部提示）
    setSelected(new Set(folders.map((f) => f.id)))
  }

  const handleSubmit = async () => {
    if (selected.size === 0 || submitting) return
    setSubmitting(true)
    try {
      const result = await submitF2CollectionImport([...selected])
      const taskId = result.task_id ?? result.import_task_id
      successFeedback()
      if (taskId) {
        Alert.alert('已提交', `开始下载 ${selected.size} 个收藏夹，可以在任务详情看进度`, [
          { text: '留在这里', style: 'cancel' },
          { text: '查看任务', onPress: () => router.replace(`/task/${taskId}`) },
        ])
      } else {
        Alert.alert('已提交', result.message ?? '任务已进入队列，可在「后台任务」查看进度')
      }
    } catch (e) {
      warningFeedback()
      const info = describeF2Error(e)
      Alert.alert(info.title, `${info.hint}\n\n${info.raw}`.trim())
    } finally {
      setSubmitting(false)
    }
  }

  if (loading) {
    return (
      <View style={styles.container}>
        <SkeletonList rows={6} />
      </View>
    )
  }

  if (error) {
    return (
      <View style={styles.container}>
        <ErrorState
          testID="f2-error"
          title={error.title}
          description={error.hint}
          onRetry={() => void load()}
        />
        {error.raw ? (
          <Pressable
            onPress={() => setShowRaw((prev) => !prev)}
            hitSlop={10}
            accessibilityRole="button"
            style={styles.rawToggle}
            testID="f2-raw-toggle"
          >
            <AppText variant="caption" color="brandText">
              {showRaw ? '收起详情' : '查看详情'}
            </AppText>
          </Pressable>
        ) : null}
        {showRaw && error.raw ? (
          <View style={styles.rawBox}>
            <AppText variant="caption" color="textTertiary">
              {error.raw}
            </AppText>
          </View>
        ) : null}
      </View>
    )
  }

  if (folders.length === 0) {
    return (
      <View style={styles.container}>
        <EmptyState
          icon="folder-open-outline"
          title="没有找到收藏夹"
          description="抖音「我的收藏」里还没有收藏夹，或者登录态已过期——可以先去电脑上确认。"
          actionLabel="重新扫描"
          onAction={() => void load()}
        />
      </View>
    )
  }

  return (
    <View style={styles.container}>
      {/* 说明 + 全选 */}
      <View style={styles.toolbar}>
        <AppText variant="caption" color="textTertiary" style={styles.tip}>
          只下载勾选的收藏夹，下载在本机电脑上执行，完成后再同步到手机素材库。
        </AppText>
        <Pressable
          onPress={handleSelectAll}
          hitSlop={10}
          accessibilityRole="button"
          accessibilityLabel={allSelected ? '取消全选' : '全选'}
          testID="f2-select-all"
        >
          <AppText variant="caption" color="brandText">
            {allSelected ? '取消全选' : '全选'}
          </AppText>
        </Pressable>
      </View>

      <FlatList
        data={folders}
        keyExtractor={(folder) => folder.id}
        contentContainerStyle={styles.list}
        renderItem={({ item }) => {
          const checked = selected.has(item.id)
          return (
            <Pressable
              testID={`f2-folder-${item.id}`}
              onPress={() => toggleFolder(item.id)}
              accessibilityRole="checkbox"
              accessibilityState={{ checked }}
              accessibilityLabel={`${item.name}，${item.total} 个作品`}
              style={({ pressed }) => [styles.row, pressed && styles.pressed]}
            >
              <Icon
                name={checked ? 'checkbox' : 'square-outline'}
                size={theme.icon.md}
                color={checked ? theme.color.brandText : theme.color.textDisabled}
              />
              <AppText variant="body" numberOfLines={1} style={styles.rowName}>
                {item.name}
              </AppText>
              <AppText variant="caption" color="textTertiary" tabularNums>
                {item.total} 个
              </AppText>
            </Pressable>
          )
        }}
        ListFooterComponent={
          selected.size === folders.length ? (
            <AppText variant="caption" color="warningText" style={styles.warn}>
              全选会把不相关的收藏夹一起下载（股票 / 哲学类），确认只要穿搭素材再提交。
            </AppText>
          ) : null
        }
      />

      {/* 底部提交条 */}
      <View style={[styles.footer, { paddingBottom: insets.bottom + 8 }]}>
        <AppText variant="caption" color="textSecondary" tabularNums style={styles.footerText}>
          已选 {selected.size} 个夹 · 共 {selectedWorks} 个作品
        </AppText>
        <Button
          testID="f2-submit"
          title={submitting ? '提交中…' : '开始下载'}
          onPress={() => void handleSubmit()}
          disabled={selected.size === 0 || submitting}
          loading={submitting}
        />
      </View>
    </View>
  )
}

const makeStyles = (t: Theme) =>
  StyleSheet.create({
    container: { flex: 1, backgroundColor: t.color.bgPage },
    toolbar: {
      flexDirection: 'row',
      alignItems: 'center',
      gap: t.space.sm,
      paddingHorizontal: t.space.lg,
      paddingVertical: t.space.sm,
    },
    tip: { flex: 1 },
    list: { paddingHorizontal: t.space.lg, paddingBottom: t.space.sm },
    row: {
      flexDirection: 'row',
      alignItems: 'center',
      gap: t.space.sm,
      paddingVertical: t.space.md,
      paddingHorizontal: t.space.sm,
      minHeight: 44,
      borderBottomWidth: StyleSheet.hairlineWidth,
      borderBottomColor: t.color.divider,
    },
    pressed: { backgroundColor: t.color.bgSubtle },
    rowName: { flex: 1 },
    warn: { marginTop: t.space.sm },
    footer: {
      flexDirection: 'row',
      alignItems: 'center',
      gap: t.space.sm,
      paddingHorizontal: t.space.lg,
      paddingTop: t.space.sm,
      borderTopWidth: StyleSheet.hairlineWidth,
      borderTopColor: t.color.divider,
      backgroundColor: t.color.bgSurface,
    },
    footerText: { flex: 1 },
    rawToggle: { alignSelf: 'center', marginTop: t.space.sm },
    rawBox: {
      margin: t.space.lg,
      padding: t.space.md,
      borderRadius: t.radius.card,
      backgroundColor: t.color.bgSubtle,
    },
  })
