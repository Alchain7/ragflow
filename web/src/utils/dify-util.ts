import { DefaultDifyConsoleApiUrl } from '@/constants/dify';

type DifyRuntimeConfig = {
  difyConsoleApiUrl?: string;
};

let runtimeConfig: DifyRuntimeConfig = {};

export const normalizeDifyConsoleApiUrl = (value: string) => {
  return value.trim().replace(/\/+$/, '');
};

export const getDifyConsoleApiUrl = () => {
  return normalizeDifyConsoleApiUrl(
    runtimeConfig.difyConsoleApiUrl || DefaultDifyConsoleApiUrl,
  );
};

export const loadDifyRuntimeConfig = async () => {
  const controller = new AbortController();
  const timeout = window.setTimeout(() => controller.abort(), 2000);

  try {
    const response = await fetch(
      `${import.meta.env.BASE_URL}conf/runtime-config.json`,
      {
        cache: 'no-store',
        signal: controller.signal,
      },
    );
    if (!response.ok) {
      return;
    }

    const data: unknown = await response.json();
    if (data && typeof data === 'object') {
      runtimeConfig = data as DifyRuntimeConfig;
    }
  } catch {
    // The build-time environment value remains available as the fallback.
  } finally {
    window.clearTimeout(timeout);
  }
};
