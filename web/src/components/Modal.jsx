import React, { useEffect, useRef } from 'react';

/**
 * Backdrop wrapper matching the legacy `.ti-modal-backdrop` behaviour:
 * click on the backdrop closes, unless the press started inside the card.
 * Unmounts children when closed. Escape is handled globally in AppProvider.
 * Props: open, onClose, id, role, ariaLabelledby, children (render the `.ti-modal-card` yourself).
 */
export default function Modal({ open, onClose, id, role, ariaLabelledby, children }) {
  const downInside = useRef(false);

  // Blur focused element on close (matches legacy blurIfInside).
  const ref = useRef(null);
  useEffect(() => {
    if (open) return undefined;
    const a = document.activeElement;
    if (ref.current && a && ref.current.contains(a) && a.blur) a.blur();
    return undefined;
  }, [open]);

  if (!open) return null;
  return (
    <div
      ref={ref}
      id={id}
      className="ti-modal-backdrop"
      role={role}
      aria-modal={role === 'dialog' ? 'true' : undefined}
      aria-labelledby={ariaLabelledby}
      onMouseDown={(e) => {
        downInside.current = e.target !== e.currentTarget;
      }}
      onClick={(e) => {
        const shouldClose = e.target === e.currentTarget && !downInside.current;
        downInside.current = false;
        if (shouldClose) onClose();
      }}
    >
      {children}
    </div>
  );
}
