// A simulated selector with independent readback. This interface defines no
// physical signals, register values, serial file names or flashing behavior.
export const routes = new Map([
  ['sim-a', 'demo/orchid'], ['sim-b', 'demo/willow'], ['sim-c', 'demo/iris'],
  ['sim-d', 'demo/cedar'], ['sim-e', 'demo/maple'],
]);

export class MockRouter {
  selected = null;
  fault = null;
  history = [];

  constructor(targets) {
    this.keys = new Map();
    for (const target of targets) {
      this.keys.set(routes.get(target.target_id), {
        target_id: target.target_id, uid: target.expected_uid,
        board_revision: target.board_revision, part: target.part,
      });
    }
  }

  capabilities() {
    return {
      adapter: 'MockRouter', router_id: 'mock-01', resource_group: 'shared-debug',
      available: true, channels: ['uart'], can_readback: this.fault !== 'no_readback',
      can_disconnect: true, exclusive: true, physical: false,
    };
  }

  inspect() {
    if (!this.capabilities().can_readback) return { known: false, selected: null };
    return { known: true, selected: this.selected && { ...this.selected } };
  }

  select(routeKey, operationId) {
    if (this.selected || !this.keys.has(routeKey)) throw new Error('模拟通道占用或映射不存在');
    this.history.push({ operationId, routeKey });
    if (this.history.length > 64) this.history.shift();
    if (this.fault === 'timeout') throw new Error('选路超时，结果未知');
    const actual = this.fault === 'wrong_target'
      ? [...this.keys.values()].find(t => t.target_id !== this.keys.get(routeKey).target_id)
      : this.keys.get(routeKey);
    this.selected = { ...actual, operationId };
    if (this.fault === 'wrong_uid') this.selected.uid = 'DEMO-UID-MISMATCH';
    return this.inspect();
  }

  disconnect(operationId) {
    if (this.selected?.operationId !== operationId || this.fault === 'disconnect') {
      throw new Error('无法确认调试路径已断开');
    }
    this.selected = null;
    return this.inspect();
  }

  recover() {
    if (this.fault) throw new Error('模拟路由尚未恢复');
    this.selected = null;
    return this.inspect();
  }
}
