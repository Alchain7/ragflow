export type ChatConfigRole = 'admin' | 'editor' | 'common';
export type ChatConfigSource = 'platform' | 'personal';

type UserRoleShape = {
  is_superuser?: boolean;
  ruoyiRoles?: string[];
  ruoyi_roles?: string[];
};

function normalizeRoles(user?: UserRoleShape) {
  return new Set(
    [...(user?.ruoyiRoles ?? []), ...(user?.ruoyi_roles ?? [])].map((role) =>
      String(role).toLowerCase(),
    ),
  );
}

export function getUserChatConfigRole(user?: UserRoleShape): ChatConfigRole {
  const roles = normalizeRoles(user);
  if (user?.is_superuser || roles.has('admin')) {
    return 'admin';
  }
  if (roles.has('editor')) {
    return 'editor';
  }
  return 'common';
}

export function normalizeChatConfigSource(
  role: ChatConfigRole,
  source?: string,
): ChatConfigSource {
  if (role === 'common') {
    return 'platform';
  }
  return source === 'personal' ? 'personal' : 'platform';
}

type ChatConfigShape = Record<string, unknown> | null | undefined;

function hasChatConfig(
  config: ChatConfigShape,
): config is Record<string, unknown> {
  return !!config && Object.keys(config).length > 0;
}

export function resolveChatConfigForSource({
  source,
  platformConfig,
  personalConfig,
}: {
  source: ChatConfigSource;
  platformConfig?: ChatConfigShape;
  personalConfig?: ChatConfigShape;
}) {
  if (source === 'platform') {
    return hasChatConfig(platformConfig) ? platformConfig : undefined;
  }

  if (hasChatConfig(personalConfig)) {
    return personalConfig;
  }

  return hasChatConfig(platformConfig) ? platformConfig : undefined;
}

export function canEditChatConfigSource(role: ChatConfigRole, source?: string) {
  const normalizedSource = normalizeChatConfigSource(role, source);
  if (role === 'admin') {
    return true;
  }
  return role === 'editor' && normalizedSource === 'personal';
}

export function canUsePersonalChatConfig(role: ChatConfigRole) {
  return role === 'admin' || role === 'editor';
}

export function canEditPlatformChatConfig(role: ChatConfigRole) {
  return role === 'admin';
}
