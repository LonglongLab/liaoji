import { nextTick, onScopeDispose, ref, watch, type Ref } from "vue";
import { isolateModal } from "@/lib/modalIsolation";

const FOCUSABLE = [
  "a[href]",
  "button:not([disabled])",
  'input:not([disabled]):not([type="hidden"])',
  "select:not([disabled])",
  "textarea:not([disabled])",
  '[tabindex]:not([tabindex="-1"])',
].join(",");

export interface ModalFocus {
  container: Ref<HTMLElement | null>;
  initial: Ref<Pick<HTMLElement, "focus"> | null>;
  onKeydown: (event: KeyboardEvent) => void;
}

const focusableInside = (root: HTMLElement): HTMLElement[] =>
  [...root.querySelectorAll(FOCUSABLE)].filter(
    (item): item is HTMLElement =>
      item instanceof HTMLElement && !item.closest("[hidden],[inert]"),
  );

const canFocusElement = (root: HTMLElement): boolean =>
  root.tabIndex >= 0 || root.hasAttribute("tabindex");

const trapTabInModal = (event: KeyboardEvent, root: HTMLElement): void => {
  const items = focusableInside(root);
  const first = items[0];
  const last = items[items.length - 1];
  if (first === undefined || last === undefined) {
    event.preventDefault();
    if (canFocusElement(root)) root.focus();
    return;
  }
  const active = document.activeElement;
  if (!(active instanceof Node) || !root.contains(active)) {
    event.preventDefault();
    (event.shiftKey ? last : first).focus();
    return;
  }
  if (event.shiftKey && active === first) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && active === last) {
    event.preventDefault();
    first.focus();
  }
};

export const useModalFocus = (open: Ref<boolean>, close: () => void): ModalFocus => {
  const container = ref<HTMLElement | null>(null);
  const initial = ref<Pick<HTMLElement, "focus"> | null>(null);
  let previous: HTMLElement | null = null;
  let isolation: ReturnType<typeof isolateModal> | null = null;
  let listening = false;
  let activationId = 0;

  const focusInsideModal = (): void => {
    const root = container.value;
    if (root === null) return;
    initial.value?.focus();
    const active = document.activeElement;
    if (active instanceof Node && root.contains(active)) return;
    const first = focusableInside(root)[0];
    if (first !== undefined) {
      first.focus();
      return;
    }
    if (canFocusElement(root)) root.focus();
  };

  const handleKeydown = (event: KeyboardEvent): void => {
    if (event.defaultPrevented || !open.value) return;
    if (isolation !== null && !isolation.isTop()) return;
    if (event.key === "Escape") {
      if (event.isComposing) return;
      event.preventDefault();
      close();
      return;
    }
    if (event.key === "Tab" && container.value !== null) {
      trapTabInModal(event, container.value);
    }
  };

  const onDocumentFocusIn = (event: FocusEvent): void => {
    if (!open.value || (isolation !== null && !isolation.isTop())) return;
    const root = container.value;
    if (root === null) return;
    const target = event.target;
    if (target instanceof Node && !root.contains(target)) {
      focusInsideModal();
    }
  };

  const detachGuards = (): void => {
    if (listening) {
      globalThis.document.removeEventListener("focusin", onDocumentFocusIn);
      globalThis.document.removeEventListener("keydown", handleKeydown);
      listening = false;
    }
    isolation?.release();
    isolation = null;
  };

  const attachGuards = (): void => {
    const root = container.value;
    if (root !== null && root.isConnected) {
      isolation?.release();
      isolation = isolateModal(root);
    }
    if (!listening) {
      globalThis.document.addEventListener("focusin", onDocumentFocusIn);
      globalThis.document.addEventListener("keydown", handleKeydown);
      listening = true;
    }
  };

  watch(
    open,
    async (isOpen) => {
      const token = ++activationId;
      if (isOpen) {
        previous =
          document.activeElement instanceof HTMLElement ? document.activeElement : null;
        await nextTick();
        if (token !== activationId || !open.value) return;
        attachGuards();
        focusInsideModal();
      } else {
        detachGuards();
        const restoreTarget = previous;
        previous = null;
        if (
          restoreTarget !== null &&
          restoreTarget.isConnected &&
          restoreTarget !== document.body &&
          !restoreTarget.classList.contains("skip-link")
        ) {
          restoreTarget.focus();
        }
      }
    },
    { immediate: true },
  );

  onScopeDispose(() => {
    activationId += 1;
    detachGuards();
    previous = null;
  });

  return { container, initial, onKeydown: handleKeydown };
};
