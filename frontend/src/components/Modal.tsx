import React, { useEffect } from 'react';
import { AnimatePresence, motion } from 'framer-motion';
import { X } from 'lucide-react';

export type ModalSize = 'sm' | 'md' | 'lg' | 'xl' | '2xl' | '4xl';

const MODAL_SIZE_MAP: Record<ModalSize, string> = {
  sm: 'max-w-sm',
  md: 'max-w-md',
  lg: 'max-w-lg',
  xl: 'max-w-xl',
  '2xl': 'max-w-2xl',
  '4xl': 'max-w-4xl',
};

interface ModalProps {
  isOpen: boolean;
  onClose: () => void;
  title: React.ReactNode;
  children: React.ReactNode;
  footer?: React.ReactNode;
  maxWidth?: string;
  size?: ModalSize;
  scrollable?: boolean;
  hideHeader?: boolean;
  disableBackdropClose?: boolean;
}

export const Modal: React.FC<ModalProps> = ({
  isOpen,
  onClose,
  title,
  children,
  footer,
  maxWidth,
  size = 'md',
  scrollable = true,
  hideHeader = false,
  disableBackdropClose = false,
}) => {
  const resolvedMaxWidth = maxWidth || MODAL_SIZE_MAP[size];

  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && isOpen && !disableBackdropClose) {
        onClose();
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [isOpen, onClose, disableBackdropClose]);

  return (
    <AnimatePresence>
      {isOpen && (
        <div className="fixed inset-0 z-[100] flex items-center justify-center p-4 sm:p-6">
          {/* Backdrop */}
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.14 }}
            onClick={disableBackdropClose ? undefined : onClose}
            className="fixed inset-0 bg-black/78 backdrop-blur-xs"
          />

          {/* Modal Container */}
          <motion.div
            initial={{ opacity: 0, scale: 0.97, y: 6 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.97, y: 6 }}
            transition={{ duration: 0.16, ease: [0.16, 1, 0.3, 1] }}
            className={`relative z-10 w-full ${resolvedMaxWidth} overflow-hidden rounded-xl border border-slate-800 bg-[#0b111a] shadow-2xl`}
          >
            {!hideHeader && (
              <div className="flex items-center justify-between border-b border-slate-800/90 px-5 py-3.5">
                <h3 className="text-sm font-semibold text-slate-100">{title}</h3>
                <button
                  type="button"
                  onClick={onClose}
                  className="inline-flex h-7 w-7 items-center justify-center rounded-lg border border-slate-800 bg-[#0f1722] text-slate-400 transition hover:border-slate-700 hover:text-white cursor-pointer"
                  aria-label="Fechar"
                >
                  <X className="h-4 w-4" />
                </button>
              </div>
            )}

            {/* Content */}
            <div className={`p-5 text-xs text-slate-300 ${scrollable ? 'max-h-[78vh] overflow-y-auto' : ''}`}>
              {children}
            </div>

            {/* Footer */}
            {footer && (
              <div className="flex justify-end gap-2 border-t border-slate-800/90 bg-[#080c12]/70 px-5 py-3.5">
                {footer}
              </div>
            )}
          </motion.div>
        </div>
      )}
    </AnimatePresence>
  );
};
