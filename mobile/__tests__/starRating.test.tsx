/** 五星评分条：点击回调、再点取消、只读态、无障碍标签。 */

import { fireEvent, render, screen } from '@testing-library/react-native'
import StarRating from '../components/ui/StarRating'

describe('StarRating', () => {
  it('5 颗星都渲染，选中数量与 value 一致（无障碍标签）', () => {
    render(<StarRating value={3} testID="stars" />)

    expect(screen.getByTestId('stars').props.accessibilityLabel).toBe('评分：3 星')
    for (const star of [1, 2, 3, 4, 5]) {
      expect(screen.getByTestId(`stars-${star}`)).toBeTruthy()
    }
  })

  it('未评分时整行标签是「未评分」', () => {
    render(<StarRating value={0} testID="stars" />)
    expect(screen.getByTestId('stars').props.accessibilityLabel).toBe('评分：未评分')
  })

  it('点第 N 颗星回调 N', () => {
    const onChange = jest.fn()
    render(<StarRating value={0} onChange={onChange} testID="stars" />)

    fireEvent.press(screen.getByTestId('stars-4'))

    expect(onChange).toHaveBeenCalledWith(4)
  })

  it('再点当前分值回调 0（取消评分）', () => {
    const onChange = jest.fn()
    render(<StarRating value={3} onChange={onChange} testID="stars" />)

    fireEvent.press(screen.getByTestId('stars-3'))

    expect(onChange).toHaveBeenCalledWith(0)
  })

  it('只读（不传 onChange）时点击不触发任何回调，也不渲染成按钮', () => {
    render(<StarRating value={2} testID="stars" />)

    const star = screen.getByTestId('stars-2')
    expect(star.props.accessibilityRole).toBeUndefined()
    fireEvent.press(star) // 不应抛错
  })

  it('disabled 时即便有 onChange 也不回调', () => {
    const onChange = jest.fn()
    render(<StarRating value={1} onChange={onChange} disabled testID="stars" />)

    fireEvent.press(screen.getByTestId('stars-5'))

    expect(onChange).not.toHaveBeenCalled()
  })

  it('越界 value 被钳到 0–5', () => {
    const { rerender } = render(<StarRating value={9} testID="stars" />)
    expect(screen.getByTestId('stars').props.accessibilityLabel).toBe('评分：5 星')

    rerender(<StarRating value={-3} testID="stars" />)
    expect(screen.getByTestId('stars').props.accessibilityLabel).toBe('评分：未评分')
  })
})
