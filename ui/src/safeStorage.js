const memoryStore = new Map();

function localStore() {
  if (typeof window === "undefined") return null;
  try {
    const store = window.localStorage;
    if (!store) return null;
    const probe = "__rivus_storage_probe__";
    store.setItem(probe, "1");
    store.removeItem(probe);
    return store;
  } catch {
    return null;
  }
}

export function getStorageItem(key) {
  const store = localStore();
  if (store) return store.getItem(key);
  return memoryStore.has(key) ? memoryStore.get(key) : null;
}

export function setStorageItem(key, value) {
  const stringValue = String(value);
  const store = localStore();
  if (store) {
    store.setItem(key, stringValue);
    return;
  }
  memoryStore.set(key, stringValue);
}

export function removeStorageItem(key) {
  const store = localStore();
  if (store) store.removeItem(key);
  memoryStore.delete(key);
}

export function hasStorageItem(key) {
  return getStorageItem(key) != null;
}
