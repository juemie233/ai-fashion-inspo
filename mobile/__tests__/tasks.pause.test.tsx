/** B 任务暂停/恢复：列表页与详情页的按钮态与接口调用。 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react-native'
import { Alert } from 'react-native'

jest.mock('expo-router', () => ({
  useRouter: () => ({ push: jest.fn(), back: jest.fn(), replace: jest.fn() }),
  useLocalSearchParams: () => ({ id: '9' }),
}))

jest.mock('../services/api', () => {
  const actual = jest.requireActual('../services/api')
  return {
    ...actual,
    apiClient: { get: jest.fn(), patch: jest.fn(), post: jest.fn(), delete: jest.fn() },
    fetchTasks: jest.fn(),
    fetchTask: jest.fn(),
    fetchTaskRuns: jest.fn(async () => []),
    fetchTaskMeta: jest.fn(),
    pauseTask: jest.fn(),
    resumeTask: jest.fn(),
    cancelTask: jest.fn(),
  }
})

import TasksScreen from '../app/tasks'
import TaskDetailScreen from '../app/task/[id]'
// eslint-disable-next-line @typescript-eslint/no-var-requires
const api = require('../services/api') as {
  fetchTasks: jest.Mock
  fetchTask: jest.Mock
  fetchTaskMeta: jest.Mock
  pauseTask: jest.Mock
  resumeTask: jest.Mock
}

function task(over: Record<string, unknown> = {}) {
  return {
    id: 9,
    type: 'batch_analyze',
    status: 'running',
    total: 10,
    done: 4,
    progress: 40,
    created_at: '2026-12-11T02:00:00Z',
    updated_at: '2026-12-11T02:01:00Z',
    error: null,
    result: null,
    ...over,
  }
}

beforeEach(() => {
  jest.clearAllMocks()
  jest.spyOn(Alert, 'alert').mockImplementation(() => {})
  api.fetchTaskMeta.mockResolvedValue({ pausable: ['batch_analyze', 'vector_backfill'] })
  api.pauseTask.mockResolvedValue(undefined)
  api.resumeTask.mockResolvedValue(undefined)
})

afterEach(() => {
  jest.restoreAllMocks()
})

describe('任务列表：暂停/继续', () => {
  it('运行中 + 白名单类型 → 有「暂停」按钮，点击调 pauseTask 并刷新', async () => {
    api.fetchTasks.mockResolvedValue({ items: [task()], total: 1, page: 1, size: 20 })

    render(<TasksScreen />)
    await waitFor(() => expect(screen.getByTestId('task-toggle-9')).toBeTruthy())
    expect(screen.getByText('暂停')).toBeTruthy()

    fireEvent.press(screen.getByTestId('task-toggle-9'))

    await waitFor(() => expect(api.pauseTask).toHaveBeenCalledWith(9))
    await waitFor(() => expect(api.fetchTasks).toHaveBeenCalledTimes(2))
  })

  it('白名单外的类型不显示暂停按钮（如 f2 下载以外的不可暂停类型）', async () => {
    api.fetchTasks.mockResolvedValue({
      items: [task({ type: 'face_scan' })],
      total: 1,
      page: 1,
      size: 20,
    })

    render(<TasksScreen />)
    await waitFor(() => expect(screen.getByTestId('task-9')).toBeTruthy())

    expect(screen.queryByTestId('task-toggle-9')).toBeNull()
  })

  it('已暂停的任务显示「继续」，点击调 resumeTask', async () => {
    api.fetchTasks.mockResolvedValue({
      items: [task({ status: 'paused' })],
      total: 1,
      page: 1,
      size: 20,
    })

    render(<TasksScreen />)
    await waitFor(() => expect(screen.getByTestId('task-toggle-9')).toBeTruthy())
    expect(screen.getByText('继续')).toBeTruthy()

    fireEvent.press(screen.getByTestId('task-toggle-9'))

    await waitFor(() => expect(api.resumeTask).toHaveBeenCalledWith(9))
  })

  it('白名单接口失败时按「都不支持」处理：不显示按钮', async () => {
    api.fetchTaskMeta.mockRejectedValue(new Error('network'))
    api.fetchTasks.mockResolvedValue({ items: [task()], total: 1, page: 1, size: 20 })

    render(<TasksScreen />)
    await waitFor(() => expect(screen.getByTestId('task-9')).toBeTruthy())

    expect(screen.queryByTestId('task-toggle-9')).toBeNull()
  })
})

describe('任务详情：暂停/继续', () => {
  it('运行中 + 白名单 → 显示「暂停任务」，点击调接口', async () => {
    api.fetchTask.mockResolvedValue(task())

    render(<TaskDetailScreen />)
    await waitFor(() => expect(screen.getByTestId('task-detail-toggle')).toBeTruthy())
    expect(screen.getByText('暂停任务')).toBeTruthy()

    fireEvent.press(screen.getByTestId('task-detail-toggle'))

    await waitFor(() => expect(api.pauseTask).toHaveBeenCalledWith(9))
  })

  it('已暂停 → 按钮文案变「继续任务」，点击调 resumeTask', async () => {
    api.fetchTask.mockResolvedValue(task({ status: 'paused' }))

    render(<TaskDetailScreen />)
    await waitFor(() => expect(screen.getByTestId('task-detail-toggle')).toBeTruthy())
    expect(screen.getByText('继续任务')).toBeTruthy()

    fireEvent.press(screen.getByTestId('task-detail-toggle'))

    await waitFor(() => expect(api.resumeTask).toHaveBeenCalledWith(9))
  })

  it('已完成任务不显示暂停/继续', async () => {
    api.fetchTask.mockResolvedValue(task({ status: 'success', done: 10 }))

    render(<TaskDetailScreen />)
    await waitFor(() => expect(screen.getByTestId('task-detail-status')).toBeTruthy())

    expect(screen.queryByTestId('task-detail-toggle')).toBeNull()
  })
})
