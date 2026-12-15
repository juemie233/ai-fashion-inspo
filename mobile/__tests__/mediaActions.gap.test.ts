/** 保存到相册 / 系统分享（补缺）：原生模块缺失、缓存目录不可用、下载/清理/分享异常。
 *
 * 既有 `mediaActions.test.ts` 覆盖正常保存/分享、权限、非 200 与分享不可用；
 * 这里补它没打到的降级路径：旧 APK 缺 expo-media-library、下载抛网络错误、
 * 清理临时文件失败不影响结果、分享面板抛错等（`utils/mediaActions.ts` 的 catch 分支）。
 */

const REMOTE = 'http://127.0.0.1:18888/api/files/images/a.jpg'
const MODULE_MISSING = '当前版本不支持该功能，请更新 App 后重试'

type MediaActions = typeof import('../utils/mediaActions')

/** 重置模块缓存并按需注入原生模块替身（可模拟「require 就抛」的旧 APK） */
function loadWith(opts: {
  throwModules?: string[]
  modules?: Record<string, unknown>
}): MediaActions {
  jest.resetModules()
  for (const name of opts.throwModules ?? []) {
    jest.doMock(name, () => {
      throw new Error('native module missing')
    })
  }
  for (const [name, mod] of Object.entries(opts.modules ?? {})) {
    jest.doMock(name, () => mod)
  }
  // eslint-disable-next-line @typescript-eslint/no-var-requires
  return require('../utils/mediaActions') as MediaActions
}

function fileSystem(over: Partial<Record<string, unknown>> = {}) {
  return {
    cacheDirectory: 'file:///cache/',
    downloadAsync: jest.fn(async () => ({ status: 200, uri: 'file:///cache/share-1.jpg' })),
    deleteAsync: jest.fn(async () => {}),
    ...over,
  }
}

function mediaLibrary() {
  return {
    requestPermissionsAsync: jest.fn(async () => ({ granted: true })),
    saveToLibraryAsync: jest.fn(async () => {}),
  }
}

afterEach(() => {
  jest.dontMock('expo-file-system')
  jest.dontMock('expo-media-library')
  jest.dontMock('expo-sharing')
  jest.resetModules()
})

describe('原生模块缺失（旧 APK 未重建）', () => {
  it('缺 expo-sharing：shareImage 提示更新 App，不崩', async () => {
    const actions = loadWith({ throwModules: ['expo-sharing'] })

    await expect(actions.shareImage(REMOTE)).resolves.toEqual({
      ok: false,
      message: MODULE_MISSING,
    })
  })

  it('缺 expo-media-library：saveImageToLibrary 提示更新 App，不崩', async () => {
    const actions = loadWith({ throwModules: ['expo-media-library'] })

    await expect(actions.saveImageToLibrary(REMOTE)).resolves.toEqual({
      ok: false,
      message: MODULE_MISSING,
    })
  })
})

describe('远程图落盘失败与清理兜底', () => {
  it('保存：缓存目录不可用 / expo-file-system 缺失时给出「请更新 App」', async () => {
    let actions = loadWith({
      modules: {
        'expo-media-library': mediaLibrary(),
        'expo-file-system': { cacheDirectory: null, downloadAsync: jest.fn(), deleteAsync: jest.fn() },
      },
    })
    await expect(actions.saveImageToLibrary(REMOTE)).resolves.toEqual({
      ok: false,
      message: MODULE_MISSING,
    })

    actions = loadWith({
      throwModules: ['expo-file-system'],
      modules: { 'expo-media-library': mediaLibrary() },
    })
    await expect(actions.saveImageToLibrary(REMOTE)).resolves.toEqual({
      ok: false,
      message: MODULE_MISSING,
    })
  })

  it('保存：下载抛网络异常 → 中文提示且不写入相册', async () => {
    const saveToLibraryAsync = jest.fn(async () => {})
    const actions = loadWith({
      modules: {
        'expo-file-system': fileSystem({
          downloadAsync: jest.fn(async () => {
            throw new Error('network down')
          }),
        }),
        'expo-media-library': {
          requestPermissionsAsync: jest.fn(async () => ({ granted: true })),
          saveToLibraryAsync: saveToLibraryAsync,
        },
      },
    })

    await expect(actions.saveImageToLibrary(REMOTE)).resolves.toEqual({
      ok: false,
      message: '下载失败，请检查网络后重试',
    })
    expect(saveToLibraryAsync).not.toHaveBeenCalled()
  })

  it('分享：下载返回 500 且清理半截文件也失败 → 仍返回 HTTP 提示，不调分享面板', async () => {
    const shareAsync = jest.fn(async () => {})
    const actions = loadWith({
      modules: {
        'expo-file-system': fileSystem({
          downloadAsync: jest.fn(async () => ({ status: 500, uri: 'file:///cache/share-1.jpg' })),
          deleteAsync: jest.fn(async () => {
            throw new Error('cleanup failed')
          }),
        }),
        'expo-sharing': { isAvailableAsync: jest.fn(async () => true), shareAsync: shareAsync },
      },
    })

    await expect(actions.shareImage(REMOTE)).resolves.toEqual({
      ok: false,
      message: '下载失败（HTTP 500），请检查网络后重试',
    })
    expect(shareAsync).not.toHaveBeenCalled()
  })

  it('分享：分享成功但清理临时文件失败 → 仍返回成功（清理失败被吞）', async () => {
    const shareAsync = jest.fn(async () => {})
    const actions = loadWith({
      modules: {
        'expo-file-system': fileSystem({
          deleteAsync: jest.fn(async () => {
            throw new Error('cleanup failed')
          }),
        }),
        'expo-sharing': { isAvailableAsync: jest.fn(async () => true), shareAsync: shareAsync },
      },
    })

    await expect(actions.shareImage(REMOTE)).resolves.toEqual({
      ok: true,
      message: '已打开分享面板',
    })
    expect(shareAsync).toHaveBeenCalledWith('file:///cache/share-1.jpg', expect.any(Object))
  })

  it('分享：系统分享面板抛错 → 中文提示，不把异常抛给页面', async () => {
    const actions = loadWith({
      modules: {
        'expo-file-system': fileSystem(),
        'expo-sharing': {
          isAvailableAsync: jest.fn(async () => true),
          shareAsync: jest.fn(async () => {
            throw new Error('native boom')
          }),
        },
      },
    })

    await expect(actions.shareImage(REMOTE)).resolves.toEqual({
      ok: false,
      message: '分享失败，请稍后重试',
    })
  })
})
