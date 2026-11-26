// 打包资源暂存：pack/web、pack/edge、pack/server、pack/media、pack/bin
import { cpSync, mkdirSync, readFileSync, rmSync, writeFileSync, existsSync } from 'node:fs';
import path from 'node:path';

const root = path.resolve('.');
const pack = path.join(root, 'pack');

for (const d of ['web', 'edge', 'server', 'media']) {
  rmSync(path.join(pack, d), { recursive: true, force: true });
}
for (const d of ['web/assets', 'web/assets/icons', 'web/edge/rules', 'edge/rules', 'server', 'media', 'bin']) {
  mkdirSync(path.join(pack, d), { recursive: true });
}

// 1) 前端（demo 与 live 共用）
const webFiles = ['index.html', 'styles.css', 'app.js', 'manifest.webmanifest', 'sw.js'];
for (const f of webFiles) cpSync(path.join(root, f), path.join(pack, 'web', f));
cpSync(path.join(root, 'assets/glb_b64.js'), path.join(pack, 'web/assets/glb_b64.js'));
cpSync(path.join(root, 'assets/greenhouse.glb'), path.join(pack, 'web/assets/greenhouse.glb'));
cpSync(path.join(root, 'assets/icons'), path.join(pack, 'web/assets/icons'), { recursive: true });

// 2) 边缘：配置（broker 指向打包内 broker 18830）+ 规则
const edgeCfg = readFileSync(path.join(root, 'edge/config.yaml'), 'utf8')
  .replace(/^(\s*port:\s*)1883\s*$/m, '$118830');
writeFileSync(path.join(pack, 'edge/edge-config.yaml'), edgeCfg);
cpSync(path.join(root, 'edge/rules/default_rules.json'), path.join(pack, 'edge/rules/default_rules.json'));
// server 以 P2_PROJECT_ROOT(web) 为根查找默认规则，镜像一份
cpSync(path.join(root, 'edge/rules/default_rules.json'), path.join(pack, 'web/edge/rules/default_rules.json'));

// 3) 服务端：模板配置（broker 18830；令牌由环境变量注入；数据目录由壳指定）
const serverCfg = readFileSync(path.join(root, 'server/config.yaml'), 'utf8')
  .replace(/^(\s*port:\s*)1883\s*$/m, '$118830')
  .replace(/^db_path:.*$/m, 'db_path: data/server.db')
  .replace(/^auth:\n  enabled: false\n  tokens: \{\}/m, 'auth:\n  enabled: true\n  tokens: {}');
writeFileSync(path.join(pack, 'server/server-config.yaml'), serverCfg);

// 4) 视频：MediaMTX 二进制与配置（无相机时仅占位）
const mt = path.join(root, 'tools/bin/mediamtx.exe');
if (existsSync(mt)) cpSync(mt, path.join(pack, 'media/mediamtx.exe'));
const mtYml = path.join(root, 'deploy/mediamtx.yml');
if (existsSync(mtYml)) cpSync(mtYml, path.join(pack, 'media/mediamtx.yml'));

console.log('staged', pack);