import { expect, test } from '@playwright/test'
import catalog from './fixtures/catalog.json' with { type: 'json' }
import { newLottery } from '../src/lottery'

async function mockApi(page: import('@playwright/test').Page) {
  const rows: any[] = [{ id: 'past', group_id: -1001, state: 'drawn', version: 3, participant_count: 12, draw_count: 12,
    created_at: 1795300000, config: { title: '往期月末福利', description: '感谢大家的日常分享', mode: 'raffle', entry_cost: 100,
      min_balance: 500, active_window_days: 7, min_active_days: 3, draw_mode: 'time', ends_at: 1795400000,
      participant_target: 10, min_participants: 2, daily_limit: 1,
      prizes: [{ name: '会员月卡', kind: 'manual', points: 0, quantity: 2, weight: 1 }] } }]
  const requests: any[] = []
  await page.route('**/api/**', async route => {
    const request = route.request(), path = new URL(request.url()).pathname
    const body = request.method() === 'GET' ? null : request.postDataJSON()
    let data: any = { items: [], total: 0 }
    if (path === '/api/me') data = { id: 1, root: true, csrf: 'test-csrf' }
    else if (path === '/api/catalog') data = catalog
    else if (path === '/api/groups') data = [{ id: -1001, title: '测试群', approved: true, enabled: true, status: 'active', settings: catalog.settings.defaults }]
    else if (path.includes('/lotteries')) {
      const id = path.split('/lotteries/')[1]?.split('/')[0]
      const existing = rows.find(row => row.id === id)
      if (request.method() !== 'GET') {
        expect(request.headers()['idempotency-key']).toBeTruthy()
        requests.push({ path, body })
      }
      if (body?.operation === 'copy') {
        data = { ...structuredClone(existing), id: `copy${rows.length}`, state: 'draft', version: 1, participant_count: 0, draw_count: 0 }
        data.config.ends_at = 0
        rows.unshift(data)
      } else if (body?.operation) {
        expect(body.version).toBe(existing.version)
        existing.version++
        if (body.operation === 'publish') {
          existing.state = 'open'
          existing.opened_at = Date.now() / 1000
        }
        if (body.operation === 'draw') existing.state = 'drawn'
        if (body.operation === 'cancel') existing.state = 'cancelled'
        if (body.operation === 'close') existing.state = 'closed'
        data = existing
      } else if (request.method() === 'PUT') {
        expect(body.version).toBe(existing.version)
        Object.assign(existing, { config: body.config, version: existing.version + 1 })
        data = existing
      } else if (request.method() === 'POST') {
        data = { id: `new${rows.length}`, group_id: -1001, config: body.config, state: 'draft', version: 1,
          participant_count: 0, draw_count: 0, created_at: 1795400000 }
        rows.unshift(data)
      } else if (existing) {
        data = { ...existing, remaining: existing.config.prizes.map((p: any) => p.quantity), entries: [], total_entries: 0,
          deliveries: existing.state === 'open' ? [{ id: 'delivery1', state: 'pending', error: '', phase: 'announcement' }] : [] }
      } else data = { items: rows, total: rows.length }
    }
    await route.fulfill({ json: data })
  })
  return requests
}

test('重新查看抽奖时恢复本场的参与记录筛选，不自动打开活动', async ({ page }) => {
  await mockApi(page)
  await page.goto('/#/lotteries?group=-1001')
  await page.getByRole('button', { name: '查看活动', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '往期月末福利' })
  const filter = dialog.locator('.el-select').filter({ has: page.getByRole('combobox', { name: '筛选参与记录' }) })
  await filter.locator('.el-select__wrapper').click()
  const query = page.waitForResponse(response => response.url().includes('entry_state=won'))
  await page.getByRole('option', { name: '已中奖', exact: true }).click()
  await query
  await expect(dialog.getByRole('button', { name: '刷新记录' })).toBeEnabled()
  await page.goto('/?return=1')
  const view = page.getByRole('button', { name: '查看活动', exact: true })
  await expect(view).toBeVisible()
  await expect(dialog).toBeHidden()
  await view.click()
  await expect(filter).toContainText('已中奖')
})

test('抽奖列表和参与记录翻页失败恢复原页码，重试成功才显示新页', async ({ page }) => {
  await mockApi(page)
  let listFailure = true, detailFailure = true
  const activity = { id: 'paging', group_id: -1001, state: 'open', version: 1, created_at: 1795300000,
    participant_count: 51, draw_count: 0, config: { ...newLottery(), title: '分页活动' } }
  await page.route('**/api/groups/*/lotteries?*', async route => {
    const number = new URL(route.request().url()).searchParams.get('page_number') || '1'
    if (number === '2' && listFailure) return route.fulfill({ status: 503, json: { detail: '活动第二页暂不可用' } })
    await route.fulfill({ json: { items: [{ ...activity, config: { ...activity.config, title: `第${number}页活动` } }], total: 21 } })
  })
  await page.route('**/api/groups/*/lotteries/paging?*', async route => {
    const number = new URL(route.request().url()).searchParams.get('page_number') || '1'
    if (number === '2' && detailFailure) return route.fulfill({ status: 503, json: { detail: '参与记录第二页暂不可用' } })
    await route.fulfill({ json: { ...activity, remaining: [1], total_entries: 51, deliveries: [],
      entries: [{ id: `entry-${number}`, user_id: 42, display_name: `第${number}页成员`, state: 'joined', created_at: 1795300000, prize_label: '', fulfilled: false, cost: 0 }] } })
  })
  await page.goto('/#/lotteries?group=-1001')
  await expect(page.getByRole('heading', { name: '第1页活动', exact: true })).toBeVisible()
  const pagination = page.locator('.el-pagination').first()
  await pagination.locator('.btn-next').click()
  await expect(page.getByText('活动第二页暂不可用', { exact: true })).toBeVisible()
  await expect(pagination.locator('.el-pager .is-active')).toHaveText('1')
  await expect(page.getByRole('heading', { name: '第1页活动', exact: true })).toBeVisible()
  listFailure = false
  await pagination.locator('.btn-next').click()
  await expect(page.getByRole('heading', { name: '第2页活动', exact: true })).toBeVisible()
  await page.getByRole('button', { name: '查看活动', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '分页活动', exact: true })
  await expect(dialog.getByText('第1页成员', { exact: true })).toBeVisible()
  await dialog.locator('.el-pagination .btn-next').click()
  await expect(dialog.getByText('参与记录第二页暂不可用', { exact: true })).toBeVisible()
  await expect(dialog.locator('.el-pager .is-active')).toHaveText('1')
  await expect(dialog.getByText('第1页成员', { exact: true })).toBeVisible()
  detailFailure = false
  await dialog.locator('.el-pagination .btn-next').click()
  await expect(dialog.getByText('第2页成员', { exact: true })).toBeVisible()
})

test('复用往期定时抽奖时忽略旧门槛，按北京时间设置单次开奖和奖品数量', async ({ page }, testInfo) => {
  const requests = await mockApi(page)
  await page.goto('/#/lotteries?group=-1001')
  await expect(page.locator('.workspace-tabs > .el-tabs__header').getByRole('tab', { name: '抽奖管理', exact: true })).toHaveAttribute('aria-selected', 'true')
  await page.getByRole('button', { name: '复用配置', exact: true }).click()
  let editor = page.getByRole('dialog', { name: '编辑抽奖草稿' })
  await expect(editor).toBeVisible()
  await expect(editor.getByRole('textbox', { name: '活动标题', exact: true })).toHaveValue('往期月末福利')
  await expect(editor).not.toContainText(/积分门槛|统计最近|至少活跃|成团|最多 20 个中奖名额/)
  await expect(editor.getByRole('radio', { name: '定时开奖' })).toBeChecked()
  const dateInput = editor.getByRole('combobox', { name: '开奖时间（北京时间）' })
  await expect(dateInput).toHaveValue('')
  await editor.getByRole('spinbutton', { name: '奖品 1 数量' }).fill('30')
  await editor.getByRole('button', { name: '添加奖品' }).click()
  await editor.getByRole('textbox', { name: '奖品 2 名称' }).fill('年卡')
  await expect(editor.getByText('共 31 个中奖名额', { exact: false })).toBeVisible()
  const title = '本月群友福利与积分参与规则的完整长标题'.repeat(3)
  await editor.getByRole('textbox', { name: '活动标题', exact: true }).fill(title)
  await dateInput.fill('2027-01-01 20:00')
  await dateInput.press('Enter')
  await editor.getByRole('button', { name: '保存草稿', exact: true }).click()
  await expect(editor).toBeHidden()
  const detail = page.getByRole('dialog', { name: title, exact: true })
  await expect(detail).not.toContainText(/积分门槛|活跃|成团/)
  await expect(detail.getByText('0 人参与', { exact: false })).toBeVisible()
  await expect(detail.getByText('抽奖草稿已保存', { exact: true })).toBeVisible()
  await expect(page.locator('.el-message')).toHaveCount(0)
  await page.screenshot({ path: testInfo.outputPath('lottery-success-with-long-title.png') })
  await detail.getByRole('button', { name: '发布到本群', exact: true }).click()
  await page.getByRole('button', { name: '确认', exact: true }).click()
  await expect(detail.getByText('进行中', { exact: true })).toBeVisible()
  await expect(detail.getByRole('button', { name: '编辑草稿', exact: true })).toHaveCount(0)
  const saved = requests.find(item => item.path.endsWith('/copy1') && item.body.config)
  for (const key of ['min_balance', 'active_window_days', 'min_active_days', 'min_participants']) {
    expect(saved.body.config).not.toHaveProperty(key)
  }
  expect(saved.body.config.prizes[0].quantity).toBe(30)
  expect(saved.body.config.draw_mode).toBe('time')
  expect(saved.body.config.ends_at).toBe(Date.parse('2027-01-01T20:00:00+08:00') / 1000)
  await detail.getByRole('button', { name: '立即开奖', exact: true }).click()
  await expect(page.locator('.el-message-box__message')).toContainText('当前有 0 人报名')
  await page.getByRole('button', { name: '确认', exact: true }).click()
  await expect(detail.getByText('已开奖', { exact: true })).toBeVisible()
  expect(requests.find(item => item.body.operation === 'draw').body.expected_participants).toBe(0)
  await page.keyboard.press('Escape')
  await expect(detail).toBeHidden()
  await expect(page.locator('.el-overlay:visible')).toHaveCount(0)
  await expect(page.locator('.el-message')).toHaveCount(0)
  await page.screenshot({ path: testInfo.outputPath('lotteries-desktop.png'), fullPage: true })
  await page.setViewportSize({ width: 390, height: 844 })
  await expect(page.getByRole('heading', { name: title })).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await page.screenshot({ path: testInfo.outputPath('lotteries-mobile.png'), fullPage: true })
})

test('可配置即时抽奖奖池、概率和每日上限，也可取消免费报名活动', async ({ page }, testInfo) => {
  const requests = await mockApi(page)
  await page.goto('/#/lotteries?group=-1001')
  await page.getByRole('button', { name: '新建抽奖', exact: true }).click()
  const editor = page.getByRole('dialog', { name: '新建抽奖', exact: true })
  await editor.getByText('定时开奖', { exact: true }).click()
  await expect(editor.getByRole('combobox', { name: '开奖时间（北京时间）' })).toBeVisible()
  await editor.getByText('满人数开奖', { exact: true }).click()
  await expect(editor.getByRole('spinbutton', { name: '开奖人数' })).toBeVisible()
  await editor.getByRole('textbox', { name: '活动标题', exact: true }).fill('每日幸运抽奖')
  await editor.locator('.el-select').filter({ has: page.getByRole('combobox', { name: '抽奖方式', exact: true }) }).locator('.el-select__wrapper').click()
  await page.getByRole('option', { name: '消耗积分，立即抽奖' }).click()
  await expect(editor.getByRole('radio', { name: '手动结束' })).toBeChecked()
  await expect(editor.getByRole('radio', { name: '满人数开奖' })).toHaveCount(0)
  await editor.getByRole('spinbutton', { name: '每次消耗积分', exact: true }).fill('20')
  await editor.getByRole('spinbutton', { name: '每人每天最多抽几次', exact: true }).fill('3')
  await editor.locator('.el-select').filter({ has: page.getByRole('combobox', { name: '奖品 1 类型' }) }).locator('.el-select__wrapper').click()
  await page.getByRole('listbox', { name: '奖品 1 类型', exact: true }).getByRole('option', { name: '自动发积分', exact: true }).click()
  await editor.getByRole('textbox', { name: '奖品 1 名称' }).fill('幸运积分')
  await editor.getByRole('spinbutton', { name: '奖品 1 数量' }).fill('10')
  await editor.getByRole('button', { name: '添加奖品', exact: true }).click()
  await editor.locator('.el-select').filter({ has: page.getByRole('combobox', { name: '奖品 2 类型' }) }).locator('.el-select__wrapper').click()
  await page.getByRole('listbox', { name: '奖品 2 类型', exact: true }).getByRole('option', { name: '未中奖', exact: true }).click()
  await editor.getByRole('spinbutton', { name: '奖品 2 概率权重' }).fill('1000000')
  await expect(editor.getByText('概率 0.0001%', { exact: true })).toBeVisible()
  await expect(editor.getByText('概率 99.9999%', { exact: true })).toBeVisible()
  await editor.getByRole('spinbutton', { name: '奖品 2 概率权重' }).fill('9')
  await expect(editor.getByText('概率 10.00%', { exact: true })).toBeVisible()
  await page.setViewportSize({ width: 390, height: 844 })
  expect(await editor.evaluate(element => element.scrollWidth <= element.clientWidth)).toBe(true)
  await page.screenshot({ path: testInfo.outputPath('instant-editor-mobile.png') })
  await editor.getByRole('button', { name: '保存草稿', exact: true }).scrollIntoViewIfNeeded()
  await page.screenshot({ path: testInfo.outputPath('instant-prizes-mobile.png') })
  await editor.getByRole('button', { name: '保存草稿', exact: true }).click()
  await expect(editor).toBeHidden()
  const body = requests.find(item => item.body.config?.title === '每日幸运抽奖').body.config
  expect(body.mode).toBe('instant')
  expect(body.daily_limit).toBe(3)
  expect(body.prizes[1]).toEqual({ name: '未中奖', kind: 'none', points: 0, quantity: 0, weight: 9 })
  const detail = page.getByRole('dialog', { name: '每日幸运抽奖', exact: true })
  await detail.getByRole('button', { name: '发布到本群', exact: true }).click()
  await page.getByRole('button', { name: '确认', exact: true }).click()
  await expect(detail.getByRole('button', { name: '结束即时抽奖', exact: true })).toBeVisible()
  await detail.getByRole('button', { name: '结束即时抽奖', exact: true }).click()
  await page.getByRole('button', { name: '确认', exact: true }).click()
  await expect(detail.getByText('已结束', { exact: true })).toBeVisible()
  await page.keyboard.press('Escape')
  await page.getByRole('button', { name: '新建抽奖', exact: true }).click()
  await editor.getByRole('textbox', { name: '活动标题', exact: true }).fill('免费福利')
  await editor.getByRole('textbox', { name: '奖品 1 名称' }).fill('礼品')
  await editor.getByRole('button', { name: '保存草稿', exact: true }).click()
  const free = page.getByRole('dialog', { name: '免费福利', exact: true })
  await free.getByRole('button', { name: '取消活动', exact: true }).click()
  await expect(page.locator('.el-message-box__message')).not.toContainText('积分')
  await page.getByRole('button', { name: '确认', exact: true }).click()
  await expect(free.getByText('已取消', { exact: true })).toBeVisible()
  await expect(free.getByRole('button', { name: '重发公告 / 结果' })).toHaveCount(0)
})
