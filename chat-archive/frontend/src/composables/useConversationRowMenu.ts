import { computed, nextTick, onBeforeUnmount, ref, watch, type Ref } from "vue";

export interface ConversationMenuTarget {
  id: string;
  displayName: string;
}

interface RowContextMenuState extends ConversationMenuTarget {
  x: number;
  y: number;
}

/**
 * 桌面端会话列表右键菜单定位、视口翻转、键盘导航与外部点击关闭（PSU-2.340）。
 * 仅在 `enabled` 为 true（本机具备 `local-conversation-delete` 能力）时拦截右键。
 */
export function useConversationRowMenu(
  enabled: Ref<boolean>,
  onRequestDelete: (target: ConversationMenuTarget) => void,
) {
  const menu = ref<RowContextMenuState | null>(null);
  const menuRef = ref<HTMLElement | null>(null);
  let returnFocus: HTMLElement | null = null;

  const close = (restoreFocus = false): void => {
    menu.value = null;
    if (restoreFocus && returnFocus?.isConnected === true) {
      returnFocus.focus({ preventScroll: true });
    }
    returnFocus = null;
  };

  const open = (event: MouseEvent, target: ConversationMenuTarget): void => {
    if (!enabled.value) return;
    event.preventDefault();
    returnFocus =
      globalThis.document.activeElement instanceof HTMLElement
        ? globalThis.document.activeElement
        : null;
    let x = event.clientX;
    let y = event.clientY;
    if (x === 0 && y === 0 && event.currentTarget instanceof HTMLElement) {
      const rect = event.currentTarget.getBoundingClientRect();
      if (rect.width > 0 || rect.height > 0) {
        x = Math.round(rect.left + Math.min(16, rect.width / 2));
        y = Math.round(rect.bottom - 4);
      }
    }
    menu.value = { id: target.id, displayName: target.displayName, x, y };
    void nextTick(() => {
      const el = menuRef.value;
      const current = menu.value;
      if (el === null || current === null) return;
      const { innerWidth, innerHeight } = globalThis;
      const width = el.offsetWidth;
      const height = el.offsetHeight;
      const flippedX = x + width > innerWidth - 4 ? Math.max(4, x - width) : x;
      const flippedY = y + height > innerHeight - 4 ? Math.max(4, y - height) : y;
      if (flippedX !== x || flippedY !== y) {
        menu.value = { ...current, x: flippedX, y: flippedY };
      }
      el.querySelector<HTMLButtonElement>('button[role="menuitem"]:not(:disabled)')?.focus({
        preventScroll: true,
      });
    });
  };

  const onKeydown = (event: KeyboardEvent): void => {
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      close(true);
      return;
    }
    if (event.key === "Tab") {
      close(false);
    }
  };

  const requestDelete = (): void => {
    const current = menu.value;
    if (current === null) return;
    const payload: ConversationMenuTarget = {
      id: current.id,
      displayName: current.displayName,
    };
    close(false);
    onRequestDelete(payload);
  };

  const style = computed(() =>
    menu.value === null
      ? {}
      : { left: `${String(menu.value.x)}px`, top: `${String(menu.value.y)}px` },
  );

  const onDocumentPointerDown = (event: Event): void => {
    const el = menuRef.value;
    if (el === null) return;
    if (event.target instanceof Node && el.contains(event.target)) return;
    close(false);
  };

  const onWindowDismiss = (): void => {
    close(false);
  };

  watch(
    () => menu.value !== null,
    (isOpen, _prev, onCleanup) => {
      if (!isOpen) return;
      globalThis.document.addEventListener("pointerdown", onDocumentPointerDown, { capture: true });
      globalThis.addEventListener("blur", onWindowDismiss);
      globalThis.addEventListener("resize", onWindowDismiss);
      onCleanup(() => {
        globalThis.document.removeEventListener("pointerdown", onDocumentPointerDown, {
          capture: true,
        });
        globalThis.removeEventListener("blur", onWindowDismiss);
        globalThis.removeEventListener("resize", onWindowDismiss);
      });
    },
  );

  watch(enabled, (value) => {
    if (!value) close(false);
  });

  onBeforeUnmount(() => {
    close(false);
  });

  return { menu, menuRef, style, open, close, onKeydown, requestDelete };
}
