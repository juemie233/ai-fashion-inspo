/** 五星评分条：0 = 未评分；再点当前分值可取消（回到 0）。
 *
 * 设计约束（与 Web 的评分契约一致）：
 * - 单用户、0–5 整数星、0 表示未评分，不显示「0 星」而是「未评分」；
 * - 只影响排序/筛选/智能合集，与 AI 质量分无关——所以不做半星、不做颜色告警。
 *
 * 可访问性：读屏用户拿不到「星」的视觉语义，所以每颗星都给「打 N 星」的标签，
 * 并把「当前分值」放在整行的标签里，避免只念出一串「按钮」。
 */

import { Pressable, StyleSheet, View } from 'react-native'
import Icon from '../Icon'
import { useStyles, useTheme } from '../../hooks/useTheme'
import type { Theme } from '../../constants/theme'
import { toggleRating } from '../../utils/rating'

interface Props {
  /** 当前评分：0 = 未评分 */
  value: number
  /** 点星回调；不传 = 只读 */
  onChange?: (rating: number) => void
  /** 星级尺寸（默认 24） */
  size?: number
  /** 提交中：禁用交互但保持展示 */
  disabled?: boolean
  testID?: string
}

const STARS = [1, 2, 3, 4, 5]

export default function StarRating({
  value,
  onChange,
  size = 24,
  disabled = false,
  testID = 'star-rating',
}: Props) {
  const theme = useTheme()
  const styles = useStyles(makeStyles)
  const current = Number.isFinite(value) ? Math.min(5, Math.max(0, Math.round(value))) : 0
  const readOnly = typeof onChange !== 'function' || disabled

  return (
    <View
      style={styles.row}
      testID={testID}
      accessibilityLabel={`评分：${current > 0 ? `${current} 星` : '未评分'}`}
    >
      {STARS.map((star) => {
        const filled = star <= current
        const icon = (
          <Icon
            name={filled ? 'star' : 'star-outline'}
            size={size}
            color={filled ? theme.color.brandFill : theme.color.textTertiary}
          />
        )
        if (readOnly) {
          return (
            <View key={star} style={styles.star} testID={`${testID}-${star}`}>
              {icon}
            </View>
          )
        }
        return (
          <Pressable
            key={star}
            testID={`${testID}-${star}`}
            onPress={() => onChange?.(toggleRating(current, star))}
            hitSlop={6}
            accessibilityRole="button"
            accessibilityLabel={filled ? `取消 ${star} 星评分` : `打 ${star} 星`}
            accessibilityState={{ selected: filled }}
            style={styles.star}
          >
            {icon}
          </Pressable>
        )
      })}
    </View>
  )
}

const makeStyles = (t: Theme) =>
  StyleSheet.create({
    row: { flexDirection: 'row', alignItems: 'center', gap: t.space.xs },
    // 触控区不小于 40（视觉 24 星 + 内边距），避免小屏误触
    star: { minWidth: 40, minHeight: 40, alignItems: 'center', justifyContent: 'center' },
  })
