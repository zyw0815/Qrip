export default function WindowDragRegion() {
  const nativeMac = typeof window !== 'undefined' && !!window.electronAPI &&
    typeof navigator !== 'undefined' && navigator.userAgent.includes('Macintosh')

  // Keep the hidden native titlebar draggable across every account/startup
  // state. Windows keeps its OS titlebar; browser pages need no drag layer.
  return nativeMac ? <div className="native-window-drag" aria-hidden="true" /> : null
}
