import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import esbuild from 'esbuild';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const rootDir = path.resolve(__dirname, '..');
const distDir = path.join(rootDir, 'dist');
const assetsDir = path.join(distDir, 'assets');
fs.mkdirSync(assetsDir, { recursive: true });

const result = await esbuild.build({
  entryPoints: [path.join(__dirname, 'src', 'app.js')],
  bundle: true,
  minify: true,
  format: 'iife',
  target: ['es2022'],
  write: false,
});

const jsCode = result.outputFiles[0].text;
const stylesDir = path.join(__dirname, 'src', 'styles');
const rawCss = fs.existsSync(stylesDir)
  ? fs.readdirSync(stylesDir)
      .filter((f) => f.endsWith('.css'))
      .sort()
      .map((f) => fs.readFileSync(path.join(stylesDir, f), 'utf8'))
      .join('\n')
  : fs.readFileSync(path.join(__dirname, 'src', 'style.css'), 'utf8');
const cssResult = await esbuild.transform(rawCss, { loader: 'css', minify: true });
const cssCode = cssResult.code;

const jsHash = crypto.createHash('sha256').update(jsCode).digest('hex').slice(0, 10);
const cssHash = crypto.createHash('sha256').update(cssCode).digest('hex').slice(0, 10);
const jsFile = `app.${jsHash}.js`;
const cssFile = `app.${cssHash}.css`;

for (const existing of fs.readdirSync(assetsDir)) {
  if (/^app\.[a-f0-9]+\.(js|css)$/.test(existing)) {
    fs.unlinkSync(path.join(assetsDir, existing));
  }
}
fs.writeFileSync(path.join(assetsDir, jsFile), jsCode, 'utf8');
fs.writeFileSync(path.join(assetsDir, cssFile), cssCode, 'utf8');

const bodyMarkup = `  <div id="appRoot"></div>
  <div id="zywooTip" class="float-tip" role="tooltip"></div>
  <div class="toast-wrap" id="toastWrap" aria-live="polite"></div>
  <input type="file" id="hiddenFilePicker" multiple style="display:none" />`;

// 1. Single-file dist/app.html (kept for MCP App embedded mode)
const safeInlineCss = cssCode.replace(/<\/style/gi, '<\\/style');
const safeInlineJs = jsCode.replace(/<\/script/gi, '<\\/script');
const singleHtml = `<!DOCTYPE html>
<html lang="zh-CN" data-theme="dark">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>zywoo工作节点</title>
  <style>${safeInlineCss}</style>
</head>
<body>
${bodyMarkup}
  <script>${safeInlineJs}</script>
</body>
</html>
`;
const outPath = path.join(distDir, 'app.html');
fs.writeFileSync(outPath, singleHtml, 'utf8');

// 2. Split-asset dist/web.html (zero inline script/style, immutable asset caching)
const webHtml = `<!DOCTYPE html>
<html lang="zh-CN" data-theme="dark">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>zywoo工作节点</title>
  <link rel="stylesheet" href="/assets/${cssFile}" />
</head>
<body>
${bodyMarkup}
  <script defer src="/assets/${jsFile}"></script>
</body>
</html>
`;
const webOutPath = path.join(distDir, 'web.html');
fs.writeFileSync(webOutPath, webHtml, 'utf8');

console.log(`Built ${outPath} (${Buffer.byteLength(singleHtml, 'utf8')} bytes)`);
console.log(`Built ${webOutPath} (${Buffer.byteLength(webHtml, 'utf8')} bytes) + /assets/${jsFile} (${Buffer.byteLength(jsCode, 'utf8')} B), /assets/${cssFile} (${Buffer.byteLength(cssCode, 'utf8')} B)`);
