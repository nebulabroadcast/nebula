import { useState, useEffect, useCallback } from 'react';

const read = (storage: Storage, key: string): unknown => {
  try {
    const item = storage.getItem(key);
    return item ? JSON.parse(item) : undefined;
  } catch (error) {
    console.error(error);
    return undefined;
  }
};

// UI state persisted per window: a reload keeps this window's state
// (sessionStorage), a new window starts from the last saved one (localStorage).
// Windows don't affect each other, unless `sync` is set: use it for data
// (saved views...) that one window must not overwrite with a stale copy.
export function useLocalStorage<T>(
  key: string,
  initialValue: T,
  { sync = false }: { sync?: boolean } = {}
): [T, (value: T | ((val: T) => T)) => void] {
  const [storedValue, setStoredValue] = useState<T>(
    () =>
      ((!sync ? read(sessionStorage, key) : undefined) ??
        read(localStorage, key) ??
        initialValue) as T
  );

  // Stable across renders (like a useState setter), and functional updates
  // get the latest value rather than the one from the last render.
  const setValue = useCallback(
    (value: T | ((val: T) => T)) => {
      setStoredValue((prev) => {
        // Allow value to be a function so we have same API as useState
        const valueToStore = value instanceof Function ? value(prev) : value;
        // Writing the same value twice is harmless if React replays this
        try {
          const json = JSON.stringify(valueToStore);
          localStorage.setItem(key, json);
          if (!sync) sessionStorage.setItem(key, json);
        } catch (error) {
          console.error(error);
        }
        return valueToStore;
      });
    },
    [key, sync]
  );

  useEffect(() => {
    if (!sync) return;
    // Fires only for writes from other windows
    const handleStorageChange = (e: StorageEvent) => {
      if (e.storageArea !== localStorage || e.key !== key) return;
      try {
        setStoredValue(e.newValue ? (JSON.parse(e.newValue) as T) : initialValue);
      } catch (error) {
        console.error(error);
      }
    };
    window.addEventListener('storage', handleStorageChange);
    return () => {
      window.removeEventListener('storage', handleStorageChange);
    };
    // initialValue left out: callers pass literals, re-subscribing each render
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, sync]);

  return [storedValue, setValue];
}
