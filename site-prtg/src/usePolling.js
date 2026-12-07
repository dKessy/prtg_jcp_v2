import { useEffect, useRef } from 'react'

/**
 * Appelle fn tout de suite, puis toutes les `ms` millisecondes.
 * En pause quand l'onglet est caché ; au retour, rafraîchit aussitôt si les données ont vieilli.
 */
export function usePolling(fn, ms, deps = []) {
  const fnRef = useRef(fn)
  fnRef.current = fn
  useEffect(() => {
    let timer = 0
    let last = 0
    const run = () => { last = Date.now(); fnRef.current() }
    const start = () => { clearInterval(timer); timer = setInterval(run, ms) }
    const onVis = () => {
      if (document.hidden) { clearInterval(timer); return }
      if (Date.now() - last >= ms) run()
      start()
    }
    run()
    if (!document.hidden) start()
    document.addEventListener('visibilitychange', onVis)
    return () => { clearInterval(timer); document.removeEventListener('visibilitychange', onVis) }
  }, [ms, ...deps]) // eslint-disable-line react-hooks/exhaustive-deps
}
