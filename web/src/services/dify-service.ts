import api from '@/utils/api';
import { getRuoyiAuthorization } from '@/utils/authorization-util';
import { getDifyConsoleApiUrl } from '@/utils/dify-util';
import { registerNextServer } from '@/utils/register-server';

const methods = {
  listVisibleApps: {
    url: api.difyVisibleApps,
    method: 'get',
  },
} as const;

const difyService = registerNextServer<keyof typeof methods>(methods);

export const listVisibleDifyApps = () => {
  const ruoyiAuthorization = getRuoyiAuthorization();
  const difyConsoleApiUrl = getDifyConsoleApiUrl();
  if (!ruoyiAuthorization || !difyConsoleApiUrl) {
    return Promise.resolve({
      data: {
        code: 0,
        data: {
          apps: [],
          total: 0,
        },
      },
    });
  }

  return difyService.listVisibleApps(
    {
      headers: {
        'X-RuoYi-Authorization': ruoyiAuthorization,
      },
    },
    true,
  );
};

export default difyService;
