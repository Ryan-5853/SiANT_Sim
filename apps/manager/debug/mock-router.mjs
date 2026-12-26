// A simulated selector with independent readback. This interface defines no
// physical signals, register values, serial file names or flashing behavior.
export const routes = new Map([
  ['sim-a', 'demo/orchid'], ['sim-b', 'demo/willow'], ['sim-c', 'demo/iris'],
  ['sim-d', 'demo/cedar'], ['sim-e', 'demo/maple'],
]);

export const mockRouterId = 'mock-01';
export const mockResourceGroup = 'shared-debug';

export class MockRouter {
  #pending = null;
  selected = null;
  fault = null;
  history = [];

  constructor(targets, clock = Date.now) {
    this.clock = clock;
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
      adapter: 'MockRouter', router_id: mockRouterId, resource_group: mockResourceGroup,
      available: this.fault !== 'offline', channels: ['uart', 'mock_update'],
      can_readback: this.fault !== 'no_readback', can_detect_external: true,
      can_disconnect: true, exclusive: true, physical: false,
    };
  }

  inspect() {
    if (this.fault === 'offline') throw new Error('模拟适配器离线');
    const known = this.capabilities().can_readback;
    return { known, selected: known && this.selected ? { ...this.selected } : null,
      observed_at_ms: this.clock(), busy: known ? !!(this.selected || this.#pending) : null,
      pending_selection: known ? !!this.#pending : null };
  }

  select(routeKey, operationId, { channel, deadline_ms }) {
    if (this.selected || this.#pending || !this.keys.has(routeKey) || !operationId ||
        !this.capabilities().channels.includes(channel) || !Number.isSafeInteger(deadline_ms) ||
        this.clock() >= deadline_ms) throw new Error('模拟通道占用或映射不存在');
    this.history.push({ operationId, routeKey });
    if (this.history.length > 64) this.history.shift();
    if (this.fault === 'timeout') {
      // An uncertain operation can still change the selector. Only a successful
      // resynchronization cancels a future completion in this mock adapter.
      this.#pending = { ...this.keys.get(routeKey), operationId, channel };
      throw new Error('选路超时，结果未知');
    }
    const actual = this.fault === 'wrong_target'
      ? [...this.keys.values()].find(t => t.target_id !== this.keys.get(routeKey).target_id)
      : this.keys.get(routeKey);
    this.selected = { ...actual, operationId, channel };
    if (this.fault === 'wrong_uid') this.selected.uid = 'DEMO-UID-MISMATCH';
    return this.inspect();
  }

  // Tests can complete a timed-out selector. Never reachable from the network.
  completeDelayed(operationId) {
    if (!this.#pending || operationId !== this.#pending.operationId) return false;
    this.selected = this.#pending;
    this.#pending = null;
    return true;
  }

  disconnect(operationId, { deadline_ms }) {
    if (this.#pending || !Number.isSafeInteger(deadline_ms) || this.clock() >= deadline_ms ||
        this.selected?.operationId !== operationId || this.fault === 'disconnect') {
      throw new Error('无法确认调试路径已断开');
    }
    this.selected = null;
    return this.inspect();
  }

  recover({ deadline_ms }) {
    if (this.fault || !Number.isSafeInteger(deadline_ms) || this.clock() >= deadline_ms) {
      throw new Error('模拟路由尚未恢复');
    }
    this.#pending = null;
    this.selected = null;
    return { ...this.inspect(), synchronized: true };
  }
}
