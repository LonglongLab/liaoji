const layers: HTMLElement[] = [];
const isolated = new WeakMap<HTMLElement, { count: number; previous: boolean }>();

/** Keep the original inert state, including when one confirmation opens above another. */
export const isolateModal = (root: HTMLElement): { isTop: () => boolean; release: () => void } => {
  const touched: HTMLElement[] = [];
  // 从弹窗根自身开始向上隔离兄弟节点，确保 Teleport 到 document.body 的直接子节点
  // 也能将 #app（含 .skip-link）置为 inert，防止焦点穿透到遮罩底层（PSU-2.302）。
  let branch: HTMLElement = root;
  while (branch !== document.body) {
    const parent: HTMLElement | null = branch.parentElement;
    if (parent === null) break;
    for (const sibling of parent.children) {
      if (!(sibling instanceof HTMLElement) || sibling === branch) continue;
      const entry = isolated.get(sibling) ?? { count: 0, previous: sibling.inert };
      entry.count += 1;
      isolated.set(sibling, entry);
      sibling.inert = true;
      touched.push(sibling);
    }
    branch = parent;
  }
  layers.push(root);
  let released = false;
  return {
    isTop: () => layers.at(-1) === root,
    release: () => {
      if (released) return;
      released = true;
      const index = layers.indexOf(root);
      if (index >= 0) layers.splice(index, 1);
      for (const element of touched) {
        const entry = isolated.get(element);
        if (entry === undefined) continue;
        entry.count -= 1;
        if (entry.count === 0) {
          element.inert = entry.previous;
          isolated.delete(element);
        }
      }
    },
  };
};
