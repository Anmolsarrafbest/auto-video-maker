import {createServer} from 'node:http';
import {readFile} from 'node:fs/promises';
import {basename, extname, join} from 'node:path';
import {once} from 'node:events';
import {chromium} from 'playwright';

const job = JSON.parse(await readFile(process.argv[2], 'utf8'));
const probe = Boolean(job.probe || process.argv.includes('--probe'));
const {dist, width, height, spec, fps} = job;
const mime = {'.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css'};
const server = createServer(async (request, response) => {
  const url = new URL(request.url, 'http://127.0.0.1');
  const path = url.pathname;
  const local = path === '/beat.mjs' ? job.sceneModule : path === '/photo.jpg' ? job.photo : null;
  if (local) {
    try {
      response.writeHead(200, {'Content-Type': path.endsWith('.mjs') ? 'text/javascript' : 'image/jpeg'})
        .end(await readFile(local));
    } catch {
      response.writeHead(404).end();
    }
    return;
  }
  const asset = path === '/' ? 'index.html' : path.startsWith('/assets/') ? 'assets/' + basename(path) : '';
  if (!asset || !Object.hasOwn(mime, extname(asset))) {
    response.writeHead(404).end();
    return;
  }
  try {
    const content = await readFile(join(dist, asset));
    response.writeHead(200, {'Content-Type': mime[extname(asset)]}).end(content);
  } catch {
    response.writeHead(404).end();
  }
});
server.listen(0, '127.0.0.1');
await once(server, 'listening');
const url = 'http://127.0.0.1:' + server.address().port;
let browser;
try {
  const options = {headless: true, args: job.browserArgs};
  try {
    browser = await chromium.launch(options);
  } catch (error) {
    if (!job.chromiumFallback) throw error;
    browser = await chromium.launch({...options, executablePath: job.chromiumFallback});
  }
  const page = await browser.newPage({viewport: {width, height}, deviceScaleFactor: 1, serviceWorkers: 'block'});
  await page.routeWebSocket('**/*', (socket) => socket.close());
  await page.route('**/*', (route) =>
    route.request().url().startsWith(url + '/') ? route.continue() : route.abort());
  let pageError;
  page.on('pageerror', (error) => {pageError = error;});
  page.on('console', (message) => {
    if (message.type() === 'error' && /WebGL|shader/i.test(message.text())) pageError = new Error(message.text());
  });
  await page.goto(url);
  if (pageError) throw pageError;
  await page.waitForFunction(() => typeof window.renderSceneBeat === 'function', {timeout: 12000});
  const devtools = await page.context().newCDPSession(page);
  if (job.sceneModule) {
    await page.evaluate(async ({spec, photo}) => window.initEphemeralBeat(await import('/beat.mjs'), spec,
      {photoUrl: photo ? '/photo.jpg' : null}), {spec, photo: Boolean(job.photo)});
  }
  if (spec.route === 'original_with_3d_overlay') {
    await devtools.send('Emulation.setDefaultBackgroundColorOverride', {color: {r: 0, g: 0, b: 0, a: 0}});
  }
  const frames = probe ? 3 : job.keyframe == null ? job.frames : 1;
  for (let frame = 0; frame < frames; frame++) {
    const time = probe ? [0, (job.frames - 1) / fps / 2, (job.frames - 1) / fps][frame]
      : job.keyframe ?? frame / fps;
    await page.evaluate(({spec, time}) => window.renderAt ? window.renderAt(time, spec.duration)
      : window.renderSceneBeat(spec, time), {spec, time});
    if (pageError) throw pageError;
    const {data} = await devtools.send('Page.captureScreenshot', {format: 'png',
      fromSurface: true, captureBeyondViewport: false, optimizeForSpeed: true});
    const png = Buffer.from(data, 'base64');
    if (!process.stdout.write(png)) await once(process.stdout, 'drain');
  }
} finally {
  await browser?.close();
  server.close();
}
