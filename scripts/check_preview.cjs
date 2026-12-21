const { chromium } = require('playwright');
const fs = require('node:fs');

async function run() {
  const {html, sample, label} = JSON.parse(fs.readFileSync(0, 'utf8'));
  const browser = await chromium.launch({channel: process.env.WORKFLOW_BROWSER_CHANNEL || 'msedge', headless:true});
  try {
    const context = await browser.newContext({serviceWorkers:'block', acceptDownloads:false});
    const page = await context.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    page.on('dialog', dialog => dialog.accept());
    page.setDefaultTimeout(2400);
    const url = 'https://workflow.invalid/';
    await context.route('**/*', route => {
      const request = new URL(route.request().url());
      if (request.origin + request.pathname !== url) return route.abort();
      return route.fulfill({contentType:'text/html; charset=utf-8',body:html,
        headers:{'Content-Security-Policy':"default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; form-action 'self'; frame-src 'none'"}});
    });
    const checks = [];
    async function check(name, action) {
      try {
        await action();
        checks.push({name,ok:true,detail:'通过'});
      } catch (error) {
        checks.push({name,ok:false,detail:error.message.slice(0,320)});
      }
    }
    await check('页面启动', async () => {
      await page.goto(url,{timeout:6000});
      const text = await page.locator('body').innerText();
      if (!text.trim() || text.includes('本次尚未生成前端页面')) throw Error('页面为空或只有占位提示');
      if (errors.length) throw Error(errors.join(' / '));
    });
    if (sample) {
      const input = page.locator('#item');
      const save = page.locator('#save');
      const records = page.locator('#records');
      await check('拒绝空白输入', async () => {
        await input.fill('   ');
        const before = await records.innerText();
        if (await save.isEnabled()) await save.click({noWaitAfter:true});
        if (before !== await records.innerText()) throw Error('空白输入改变了记录列表');
      });
      await check('新增并展示记录', async () => {
        await page.reload();
        await input.fill(sample);
        await save.click({noWaitAfter:true});
        await records.getByText(sample,{exact:false}).first().waitFor({state:'visible'});
        if (!(await page.locator('body').innerText()).includes(label)) throw Error('未显示业务名称');
      });
      await check('刷新后保留记录', async () => {
        await page.reload();
        await records.getByText(sample,{exact:false}).first().waitFor({state:'visible'});
      });
      await check('删除记录并持久化', async () => {
        await page.locator('#records [data-delete]').first().click();
        await page.reload();
        if ((await records.innerText()).includes(sample)) throw Error('刷新后记录仍存在');
      });
    }
    if (errors.length) checks.push({name:'脚本运行',ok:false,detail:errors.join(' / ').slice(0,320)});
    process.stdout.write(JSON.stringify(checks));
  } finally { await browser.close(); }
}
run().catch(error => {console.error(error.message);process.exitCode=1;});
