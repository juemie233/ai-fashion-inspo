/** 批量打星弹层：先选星，再确认提交（避免多选态误触立刻改一批素材）。
 *
 * 与详情页的「点星即提交」不同：这里一次会改多条，所以要求二次确认；
 * 选 0 星（再点当前星）表示**清除评分**，按钮文案会跟着变，避免用户以为没生效。
 */

import { useEffect, useState } from 'react'
import { StyleSheet, View } from 'react-native'
import BottomSheet from './ui/BottomSheet'
import StarRating from './ui/StarRating'
import Button from './ui/Button'
import AppText from './ui/AppText'
import { useStyles } from '../hooks/useTheme'
import { ratingLabel } from '../utils/rating'
import type { Theme } from '../constants/theme'

interface Props {
  visible: boolean
  /** 选中的素材数量（只用于文案） */
  count: number
  onClose: () => void
  /** 提交：rating 为 0 表示清除评分 */
  onSubmit: (rating: number) => void
  /** 提交中 */
  busy?: boolean
}

export default function RatingSheet({ visible, count, onClose, onSubmit, busy = false }: Props) {
  const styles = useStyles(makeStyles)
  const [draft, setDraft] = useState(0)

  // 每次打开都从「未评分」开始，避免沿用上一次的草稿值误改
  useEffect(() => {
    if (visible) setDraft(0)
  }, [visible])

  return (
    <BottomSheet
      visible={visible}
      title="批量打星"
      onClose={onClose}
      testID="rating-sheet"
      footer={
        <View style={styles.footer}>
          <Button title="取消" variant="ghost" onPress={onClose} disabled={busy} />
          <Button
            title={draft === 0 ? `清除评分（${count} 张）` : `打 ${draft} 星（${count} 张）`}
            onPress={() => onSubmit(draft)}
            loading={busy}
            testID="rating-sheet-submit"
          />
        </View>
      }
    >
      <View style={styles.body}>
        <AppText variant="bodySm" color="textSecondary">
          已选 {count} 张，打星会覆盖这些素材原有的评分。
        </AppText>
        <View style={styles.stars}>
          <StarRating
            value={draft}
            onChange={setDraft}
            size={34}
            testID="rating-sheet-stars"
            disabled={busy}
          />
        </View>
        <AppText variant="caption" color="textTertiary">
          当前选择：{ratingLabel(draft)}（点同一颗星可取消 / 清除评分）
        </AppText>
      </View>
    </BottomSheet>
  )
}

const makeStyles = (t: Theme) =>
  StyleSheet.create({
    body: { paddingHorizontal: t.space.lg, paddingBottom: t.space.lg, gap: t.space.md },
    stars: { alignItems: 'center', paddingVertical: t.space.sm },
    footer: { flexDirection: 'row', justifyContent: 'flex-end', gap: t.space.md },
  })
