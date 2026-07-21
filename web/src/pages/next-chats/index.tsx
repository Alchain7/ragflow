import { CardContainer } from '@/components/card-container';
import { EmptyCardType } from '@/components/empty/constant';
import { EmptyAppCard } from '@/components/empty/empty';
import { HomeCard } from '@/components/home-card';
import ListFilterBar from '@/components/list-filter-bar';
import { RenameDialog } from '@/components/rename-dialog';
import { Button } from '@/components/ui/button';
import { RAGFlowPagination } from '@/components/ui/ragflow-pagination';
import {
  useFetchChatList,
  useFetchDifyVisibleApps,
} from '@/hooks/use-chat-request';
import { IDifyVisibleApp } from '@/interfaces/database/chat';
import { pick } from 'lodash';
import { MoreHorizontal, Plus } from 'lucide-react';
import { useCallback, useEffect, useMemo } from 'react';
import { useTranslation } from 'react-i18next';
import { useSearchParams } from 'react-router';
import { ChatCard } from './chat-card';
import { useCreateChatDialog } from './hooks/use-create-chat';
import { useRenameChat } from './hooks/use-rename-chat';

const UNCATEGORIZED_DIFY_AGENT_TYPE = 'uncategorized';

function formatDifyAgentType(type: string) {
  if (type === UNCATEGORIZED_DIFY_AGENT_TYPE) {
    return 'Uncategorized';
  }
  return type
    .split(/[_\-\s]+/)
    .filter(Boolean)
    .map((part) => part.slice(0, 1).toUpperCase() + part.slice(1))
    .join(' ');
}

function DifyAgentCard({ data }: { data: IDifyVisibleApp }) {
  const status = data.callable
    ? 'Ready'
    : data.api_enabled
      ? 'Missing API key'
      : 'API disabled';

  return (
    <HomeCard
      data={{
        name: data.name,
        description: `Dify Agent - ${status}`,
        avatar: 'D',
      }}
      moreDropdown={<MoreHorizontal className="size-4 text-text-tertiary" />}
      extra={
        <div className="text-xs text-text-tertiary truncate">
          {data.service_api_url}
        </div>
      }
      testId="dify-agent-card"
    />
  );
}

export default function ChatList() {
  const { data, setPagination, pagination, handleInputChange, searchString } =
    useFetchChatList();
  const { data: difyData, loading: difyLoading } = useFetchDifyVisibleApps();
  const { t } = useTranslation();
  const {
    initialChatName,
    chatRenameVisible,
    showChatRenameModal,
    hideChatRenameModal,
    onChatRenameOk,
    chatRenameLoading,
  } = useRenameChat();
  const {
    createChatVisible,
    showCreateChatModal,
    hideCreateChatModal,
    onCreateChatOk,
    createChatLoading,
  } = useCreateChatDialog();

  const handlePageChange = useCallback(
    (page: number, pageSize?: number) => {
      setPagination({ page, pageSize });
    },
    [setPagination],
  );

  const handleShowCreateModal = useCallback(() => {
    showCreateChatModal();
  }, [showCreateChatModal]);

  const [searchParams, setSearchParams] = useSearchParams();
  const isCreate = searchParams.get('isCreate') === 'true';
  useEffect(() => {
    if (isCreate) {
      handleShowCreateModal();
      searchParams.delete('isCreate');
      setSearchParams(searchParams);
    }
  }, [isCreate, handleShowCreateModal, searchParams, setSearchParams]);

  const difyGroups = useMemo(() => {
    const keyword = searchString.trim().toLowerCase();
    const apps = (difyData.apps || []).filter((app) => {
      if (!keyword) {
        return true;
      }
      return (
        app.name.toLowerCase().includes(keyword) ||
        (app.agent_type || '').toLowerCase().includes(keyword)
      );
    });

    return apps.reduce<Record<string, IDifyVisibleApp[]>>((groups, app) => {
      const type = app.agent_type || UNCATEGORIZED_DIFY_AGENT_TYPE;
      groups[type] = [...(groups[type] || []), app];
      return groups;
    }, {});
  }, [difyData.apps, searchString]);

  const difyGroupEntries = useMemo(
    () =>
      Object.entries(difyGroups).sort(([left], [right]) =>
        left.localeCompare(right),
      ),
    [difyGroups],
  );
  const difyAppCount = difyGroupEntries.reduce(
    (total, [, apps]) => total + apps.length,
    0,
  );

  const renameDialogProps = useMemo(() => {
    if (chatRenameVisible) {
      return {
        hideModal: hideChatRenameModal,
        onOk: onChatRenameOk,
        initialName: initialChatName,
        loading: chatRenameLoading,
        title: initialChatName,
      };
    }
    if (createChatVisible) {
      return {
        hideModal: hideCreateChatModal,
        onOk: onCreateChatOk,
        initialName: '',
        loading: createChatLoading,
        title: t('chat.createChat'),
      };
    }
    return null;
  }, [
    chatRenameVisible,
    createChatVisible,
    hideChatRenameModal,
    onChatRenameOk,
    initialChatName,
    chatRenameLoading,
    hideCreateChatModal,
    onCreateChatOk,
    createChatLoading,
    t,
  ]);

  return (
    <>
      <article className="size-full flex flex-col" data-testid="chats-list">
        <header className="px-5 pt-8 mb-4">
          <ListFilterBar
            title={t('chat.chatApps')}
            icon="chats"
            onSearchChange={handleInputChange}
            searchString={searchString}
          >
            <Button data-testid="create-chat" onClick={handleShowCreateModal}>
              <Plus className="size-[1em]" />
              {t('chat.createChat')}
            </Button>
          </ListFilterBar>
        </header>

        {data.chats?.length || difyAppCount ? (
          <>
            <CardContainer className="flex-1 overflow-auto px-5">
              {data.chats.map((x) => (
                <ChatCard
                  key={x.id}
                  data={x}
                  showChatRenameModal={showChatRenameModal}
                />
              ))}
              {difyGroupEntries.map(([type, apps]) => (
                <section key={type} className="col-span-full">
                  <h3 className="mb-3 text-sm font-medium text-text-secondary">
                    Dify - {formatDifyAgentType(type)}
                  </h3>
                  <CardContainer>
                    {apps.map((app) => (
                      <DifyAgentCard key={app.id} data={app} />
                    ))}
                  </CardContainer>
                </section>
              ))}
            </CardContainer>

            {data.chats?.length ? (
              <footer className="mt-4 px-5 pb-5">
                <RAGFlowPagination
                  {...pick(pagination, 'current', 'pageSize')}
                  total={pagination.total}
                  onChange={handlePageChange}
                />
              </footer>
            ) : null}
          </>
        ) : difyLoading ? null : (
          <div className="flex-1 flex items-center justify-center">
            <EmptyAppCard
              showIcon
              size="large"
              className="w-[480px] p-14"
              isSearch={Boolean(searchString)}
              type={EmptyCardType.Chat}
              onClick={searchString ? undefined : () => handleShowCreateModal()}
              testId="chats-empty-create"
            />
          </div>
        )}
      </article>

      {renameDialogProps && (
        <RenameDialog {...renameDialogProps}></RenameDialog>
      )}
    </>
  );
}
