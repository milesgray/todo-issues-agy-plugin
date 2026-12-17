import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';

const closeListeners = new Set();

/** Imperatively close any open FileLinkTooltip instance. */
export function closeFileLinkTooltip() {
  closeListeners.forEach((fn) => fn());
}

/**
 * Delegated floating IDE-opener tooltip for `.gv-file-link` and `.ti-file-link` elements.
 * Mount once near the root of the React tree.
 */
export default function FileLinkTooltip({
  openFileEndpoint = '/api/open-file',
  onOpenFile = null,
  selector = '.gv-file-link, .ti-file-link',
}) {
  const [tooltip, setTooltip] = useState(null); // { rawPath, displayPath, endpoint, rect }
  const [status, setStatus] = useState('Click path to open in IDE');
  const [pos, setPos] = useState({ top: 0, left: 0 });
  const tipRef = useRef(null);
  const triggerRef = useRef(null);
  const closeTimerRef = useRef(null);

  const optsRef = useRef({ openFileEndpoint, onOpenFile, selector });
  optsRef.current = { openFileEndpoint, onOpenFile, selector };

  const close = useCallback(() => {
    if (closeTimerRef.current) {
      clearTimeout(closeTimerRef.current);
      closeTimerRef.current = null;
    }
    if (triggerRef.current) {
      triggerRef.current.classList.remove('active');
      triggerRef.current = null;
    }
    setTooltip(null);
  }, []);

  useEffect(() => {
    closeListeners.add(close);
    return () => {
      closeListeners.delete(close);
      close();
    };
  }, [close]);

  useEffect(() => {
    if (typeof document === 'undefined') return undefined;

    const onDocClick = (e) => {
      if (e.target.closest('.gv-file-tooltip')) return;

      const trigger = e.target.closest(optsRef.current.selector);
      if (trigger) {
        e.preventDefault();
        e.stopPropagation();
        if (triggerRef.current === trigger) {
          close();
          return;
        }
        if (triggerRef.current) {
          triggerRef.current.classList.remove('active');
        }
        if (closeTimerRef.current) {
          clearTimeout(closeTimerRef.current);
          closeTimerRef.current = null;
        }
        const rawPath = trigger.getAttribute('data-file-path') || '';
        const customEndpoint = trigger.getAttribute('data-open-file-endpoint') || '';
        const displayPath = rawPath.replace(/^file:\/\//, '');
        trigger.classList.add('active');
        triggerRef.current = trigger;
        setStatus('Click path to open in IDE');
        setTooltip({
          rawPath,
          displayPath,
          endpoint: customEndpoint || optsRef.current.openFileEndpoint || '/api/open-file',
          rect: trigger.getBoundingClientRect(),
        });
        return;
      }

      close();
    };

    const onKeyDown = (e) => {
      if (e.key === 'Escape') close();
    };

    document.addEventListener('click', onDocClick);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('click', onDocClick);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [close]);

  useLayoutEffect(() => {
    if (!tooltip || !tipRef.current) return;
    const tipRect = tipRef.current.getBoundingClientRect();
    const { rect } = tooltip;
    const top = Math.max(8, Math.min(window.innerHeight - tipRect.height - 8, rect.bottom + 6));
    const left = Math.max(8, Math.min(window.innerWidth - tipRect.width - 8, rect.left));
    setPos({ top, left });
  }, [tooltip]);

  const handleOpen = async (e) => {
    e.preventDefault();
    e.stopPropagation();
    if (!tooltip) return;
    setStatus('Opening…');
    try {
      if (typeof optsRef.current.onOpenFile === 'function') {
        const customRes = await optsRef.current.onOpenFile(tooltip.rawPath);
        setStatus((customRes && customRes.message) || 'Opened');
        closeTimerRef.current = setTimeout(close, 1100);
        return;
      }
      const resp = await fetch(tooltip.endpoint, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path: tooltip.rawPath }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        setStatus(data.detail || 'Failed to open');
        return;
      }
      setStatus(data.message || 'Opened');
      closeTimerRef.current = setTimeout(close, 1100);
    } catch (err) {
      setStatus((err && err.message) || 'Error opening file');
    }
  };

  if (!tooltip) return null;

  return (
    <div
      ref={tipRef}
      className="gv-file-tooltip"
      role="dialog"
      style={{ top: `${pos.top}px`, left: `${pos.left}px` }}
    >
      <button
        type="button"
        className="gv-file-tooltip-path"
        data-open-file={tooltip.rawPath}
        data-open-file-endpoint={tooltip.endpoint}
        title="Click to open in IDE"
        onClick={handleOpen}
      >
        {tooltip.displayPath}
      </button>
      <span className="gv-file-tooltip-status">{status}</span>
    </div>
  );
}
