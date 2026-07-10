import { useSetModalState } from '@/hooks/common-hooks';
import { useCreateChat, useFetchChatConfig } from '@/hooks/use-chat-request';
import { useFetchDefaultModelDictionary } from '@/hooks/use-llm-request';
import { buildPromptConfigForDatasetIds } from '@/utils/chat-prompt-mode';
import { useCallback, useMemo } from 'react';
import { useTranslation } from 'react-i18next';

export const useCreateChatDialog = () => {
  const {
    visible: createChatVisible,
    hideModal: hideCreateChatModal,
    showModal: showCreateChatModal,
  } = useSetModalState();
  const { createChat, loading: createLoading } = useCreateChat();
  const { t } = useTranslation();
  const defaultModelDictionary =
    useFetchDefaultModelDictionary(createChatVisible);
  const { data: platformChatConfig } = useFetchChatConfig(
    'platform',
    undefined,
    createChatVisible,
  );

  const InitialData = useMemo(() => {
    const config = platformChatConfig?.config ?? {};
    return {
      name: '',
      icon: '',
      language: 'English',
      description: '',
      dataset_ids: config.dataset_ids ?? [],
      prompt_config:
        config.prompt_config ??
        buildPromptConfigForDatasetIds(
          [],
          t('chat.systemInitialValue'),
          t('chat.setAnOpenerInitial'),
        ),
      llm_id: config.llm_id || defaultModelDictionary?.llm_id,
      llm_setting: config.llm_setting ?? {},
      similarity_threshold: config.similarity_threshold ?? 0.2,
      vector_similarity_weight: config.vector_similarity_weight ?? 0.3,
      top_n: config.top_n ?? 8,
      top_k: config.top_k ?? 1024,
      rerank_id: config.rerank_id ?? '',
      meta_data_filter: config.meta_data_filter,
      chat_config_source: 'platform',
    };
  }, [t, defaultModelDictionary?.llm_id, platformChatConfig?.config]);

  const onCreateChatOk = useCallback(
    async (name: string) => {
      const ret = await createChat({ ...InitialData, name });
      if (ret === 0) {
        hideCreateChatModal();
      }
    },
    [InitialData, createChat, hideCreateChatModal],
  );

  return {
    createChatLoading: createLoading,
    onCreateChatOk,
    createChatVisible,
    hideCreateChatModal,
    showCreateChatModal,
  };
};
