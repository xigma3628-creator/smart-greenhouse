// 生成 GitHub 发布树：F:\草莓大棚\smart-greenhouse（清洗密钥/产物，含 Pages 静态站与 RepoWiki）
import { cpSync, mkdirSync, readFileSync, writeFileSync, rmSync, existsSync } from 'node:fs';
import path from 'node:path';

const SRC = path.resolve('F:/草莓大棚/智能系统-演示');
const OUT = path.resolve('F:/草莓大棚/smart-greenhouse');
const WIKI = path.resolve('F:/草莓大棚/.qoder/repowiki');

rmSync(OUT, { recursive: true, force: true });
mkdirSync(OUT, { recursive: true });

const skip = (p) => /node_modules|__pycache__|\.db(-shm|-wal)?$|edge_buffer\.db|\.log$|pack$|dist|build|交付|自检截图/.test(p);

function copyDir(src, dst, filter) {
  if (!existsSync(src)) return;
  cpSync(src, dst, {
    recursive: true,
    filter: (s) => {
      if (skip(s)) return false;
      const r = path.relative(src, s).replace(/\\/g, '/');
      return filter ? filter(r) : true;
    },
  });
}

// 1) Pages 静态站（仓库根）
for (const f of ['index.html', 'styles.css', 'app.js', 'manifest.webmanifest', 'sw.js', 'package.json', 'package-lock.json']) {
  cpSync(path.join(SRC, f), path.join(OUT, f));
}
copyDir(path.join(SRC, 'assets'), path.join(OUT, 'assets'), (r) => !r.includes('greenhouse.glb')); // glb_b64 足够跑 Pages
cpSync(path.join(SRC, 'assets', 'greenhouse.glb'), path.join(OUT, 'assets', 'greenhouse.glb'));    // 源码完整性

// 2) 源码
copyDir(path.join(SRC, 'src'), path.join(OUT, 'src'));
copyDir(path.join(SRC, 'desktop'), path.join(OUT, 'desktop'));
copyDir(path.join(SRC, 'edge'), path.join(OUT, 'edge'));
copyDir(path.join(SRC, 'server'), path.join(OUT, 'server'), (r) => r !== 'config.yaml' && !r.startsWith('data/'));
copyDir(path.join(SRC, 'deploy'), path.join(OUT, 'deploy'));
copyDir(path.join(SRC, 'tools'), path.join(OUT, 'tools'), (r) => !r.startsWith('bin/'));

// 3) 服务端配置示例（去密钥）
const cfg = readFileSync(path.join(SRC, 'server', 'config.yaml'), 'utf8')
  .replace(/vapid_public_key: ".*"/, 'vapid_public_key: ""')
  .replace(/vapid_private_key: ".*"/, 'vapid_private_key: ""');
writeFileSync(path.join(OUT, 'server', 'config.example.yaml'), cfg);

// 4) 阶段文档（md）+ P6 证据截图
mkdirSync(path.join(OUT, '阶段包', '证据-P6'), { recursive: true });
import { readdirSync } from 'node:fs';
for (const f of readdirSync(path.join(SRC, '阶段包'))) {
  if (f.endsWith('.md')) cpSync(path.join(SRC, '阶段包', f), path.join(OUT, '阶段包', f));
}
for (const f of readdirSync(path.join(SRC, '阶段包', '证据-P6'))) {
  if (/\.(png|json)$/.test(f)) cpSync(path.join(SRC, '阶段包', '证据-P6', f), path.join(OUT, '阶段包', '证据-P6', f));
}

// 5) RepoWiki：docs/wiki 下，file:// 链接改为仓库相对路径
const wikiSrc = path.join(WIKI, 'zh');
const wikiDst = path.join(OUT, 'docs', 'wiki');
mkdirSync(wikiDst, { recursive: true });
copyDir(wikiSrc, wikiDst, () => true);
const indexPath = path.join(WIKI, 'knowledge', 'zh', '_index.yaml');
if (existsSync(indexPath)) {
  mkdirSync(path.join(OUT, 'docs', 'wiki', 'knowledge'), { recursive: true });
  cpSync(indexPath, path.join(OUT, 'docs', 'wiki', 'knowledge', '_index.yaml'));
}
// 重写绝对 file:// 链接 → 相对仓库根
const rewrite = (dir) => {
  for (const ent of readdirSync(dir, { withFileTypes: true })) {
    const p = path.join(dir, ent.name);
    if (ent.isDirectory()) { rewrite(p); continue; }
    if (!ent.name.endsWith('.md')) continue;
    let s = readFileSync(p, 'utf8');
    s = s.replace(/file:\/\/智能系统-演示\//g, '../../../../');
    writeFileSync(p, s);
  }
};
rewrite(path.join(wikiDst, 'content'));

// 6) 索引页
const docsIndex = ['# 项目知识库（RepoWiki）', '', '## 内容', ''];
for (const f of readdirSync(path.join(wikiDst, 'content'))) {
  if (f.endsWith('.md')) docsIndex.push(`- [${f.replace(/\.md$/, '')}](content/${encodeURIComponent(f).replace(/%2F/g, '/')})`);
}
writeFileSync(path.join(wikiDst, 'README.md'), docsIndex.join('\n') + '\n');

console.log('publish tree ready:', OUT);