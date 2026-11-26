// P1 开发用 MQTT broker（aedes，仅本机联调；生产用 Mosquitto）
import { createServer } from 'node:net';
import { Aedes } from 'aedes';

const aedes = await Aedes.createBroker();
const port = Number(process.env.MQTT_PORT || 1883);
const server = createServer(aedes.handle);

server.listen(port, '127.0.0.1', () => {
  console.log(`[broker] listening 127.0.0.1:${port}`);
});
aedes.on('client', (c) => console.log(`[broker] + ${c.id}`));
aedes.on('clientDisconnect', (c) => console.log(`[broker] - ${c.id}`));
process.on('SIGINT', () => {
  server.close();
  aedes.close();
  process.exit(0);
});