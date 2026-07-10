import { Button } from '@/components/ui/button';
import { Form } from '@/components/ui/form';
import { ScrollArea } from '@/components/ui/scroll-area';
import { RAGFlowSelect } from '@/components/ui/select';
import { Separator } from '@/components/ui/separator';
import { DatasetMetadata } from '@/constants/chat';
import { useSetModalState } from '@/hooks/common-hooks';
import {
  useFetchChat,
  useFetchChatConfig,
  useSetChatConfig,
  useUpdateChat,
} from '@/hooks/use-chat-request';
import { useFindLlmByUuid } from '@/hooks/use-llm-request';
import { useFetchUserInfo } from '@/hooks/use-user-setting-request';
import { cn } from '@/lib/utils';
import {
  canEditChatConfigSource,
  canUsePersonalChatConfig,
  getUserChatConfigRole,
  normalizeChatConfigSource,
  resolveChatConfigForSource,
  type ChatConfigSource,
} from '@/utils/chat-config-scope';
import { normalizePromptConfigForDatasetIds } from '@/utils/chat-prompt-mode';
import {
  removeUselessFieldsFromValues,
  setLLMSettingEnabledValues,
} from '@/utils/form';
import { zodResolver } from '@hookform/resolvers/zod';
import { isEmpty, isEqual, omit } from 'lodash';
import { LucidePanelRightClose, LucideSettings } from 'lucide-react';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useForm, useWatch } from 'react-hook-form';
import { useTranslation } from 'react-i18next';
import { useParams } from 'react-router';
import { z } from 'zod';
import ChatBasicSetting from './chat-basic-settings';
import { ChatModelSettings } from './chat-model-settings';
import { ChatPromptEngine } from './chat-prompt-engine';
import { SavingButton } from './saving-button';
import { useChatSettingSchema } from './use-chat-setting-schema';

type ChatSettingsProps = { hasSingleChatBox: boolean };

export function ChatSettings({ hasSingleChatBox }: ChatSettingsProps) {
  const formSchema = useChatSettingSchema();
  const { data } = useFetchChat();
  const { updateChat, loading } = useUpdateChat();
  const { setChatConfig, loading: settingConfigLoading } = useSetChatConfig();
  const { data: userInfo } = useFetchUserInfo();
  const findLlmByUuid = useFindLlmByUuid();
  const { id } = useParams();
  const { t } = useTranslation();

  const { visible: settingVisible, switchVisible: switchSettingVisible } =
    useSetModalState(false);
  const role = data.chat_config_role ?? getUserChatConfigRole(userInfo);
  const [selectedSource, setSelectedSource] =
    useState<ChatConfigSource>('platform');
  const canUsePersonal = canUsePersonalChatConfig(role);
  const canEditSelectedSource = canEditChatConfigSource(role, selectedSource);
  const { data: platformChatConfig } = useFetchChatConfig(
    'platform',
    undefined,
    settingVisible,
  );
  const { data: personalChatConfig } = useFetchChatConfig(
    'personal',
    id,
    settingVisible && canUsePersonal && !!id,
  );
  const sourceOptions = useMemo(
    () => [
      { label: '统一平台配置', value: 'platform' },
      { label: '我的个性化配置', value: 'personal' },
    ],
    [],
  );

  type FormSchemaType = z.infer<typeof formSchema>;

  const form = useForm<FormSchemaType>({
    resolver: zodResolver(formSchema),
    shouldUnregister: false,
    defaultValues: {
      name: '',
      icon: '',
      description: '',
      dataset_ids: [],
      prompt_config: {
        quote: true,
        keyword: false,
        tts: false,
        use_kg: false,
        refine_multiturn: true,
        system: '',
        parameters: [],
        reasoning: false,
        cross_languages: [],
        toc_enhance: false,
        reference_metadata: {
          include: false,
          fields: undefined,
        },
      },
      top_n: 8,
      similarity_threshold: 0.2,
      vector_similarity_weight: 0.2,
      top_k: 1024,
      meta_data_filter: {
        method: DatasetMetadata.Disabled,
        manual: [],
      },
    },
  });
  const watchedDatasetIds = useWatch({
    control: form.control,
    name: 'dataset_ids',
  });

  const buildFormValues = useCallback(
    (baseData: Record<string, any>, scopedConfig?: Record<string, any>) => {
      const mergedData = {
        ...baseData,
        ...(scopedConfig ?? {}),
      };
      const llmSettingEnabledValues = setLLMSettingEnabledValues(
        mergedData.llm_setting,
      );
      const referenceMetadata = mergedData?.prompt_config?.reference_metadata;
      const normalizedReferenceMetadata =
        referenceMetadata &&
        Array.isArray(referenceMetadata.fields) &&
        referenceMetadata.fields.length === 0
          ? { ...referenceMetadata, fields: undefined }
          : referenceMetadata;

      return {
        ...mergedData,
        prompt_config: {
          ...mergedData.prompt_config,
          reference_metadata: normalizedReferenceMetadata,
        },
        ...llmSettingEnabledValues,
      };
    },
    [],
  );

  async function onSubmit(values: FormSchemaType) {
    const nextValues: Record<string, any> = removeUselessFieldsFromValues(
      values,
      'llm_setting.',
    );
    const referenceMetadata = nextValues?.prompt_config?.reference_metadata;
    if (
      referenceMetadata &&
      Array.isArray(referenceMetadata.fields) &&
      referenceMetadata.fields.length === 0
    ) {
      referenceMetadata.fields = undefined;
    }

    // Add model_type to llm_setting based on the selected llm_id
    if (nextValues.llm_id) {
      nextValues.llm_setting = {
        ...nextValues.llm_setting,
        model_type: findLlmByUuid(nextValues.llm_id)?.model_type || 'chat',
      };
    }
    nextValues.prompt_config = normalizePromptConfigForDatasetIds(
      nextValues.prompt_config,
      nextValues.dataset_ids ?? [],
      t('chat.systemInitialValue'),
    );

    if (selectedSource === 'platform') {
      if (role === 'admin') {
        await setChatConfig({
          scope: 'platform',
          config: nextValues,
        });
      } else {
        updateChat({
          chatId: id!,
          params: { chat_config_source: 'platform' },
        });
      }
      return;
    }

    updateChat({
      chatId: id!,
      params: {
        ...omit(data, [
          'operator_permission',
          'tenant_id',
          'created_by',
          'create_time',
          'create_date',
          'update_time',
          'update_date',
          'id',
        ]),
        ...nextValues,
        chat_config_source: 'personal',
      },
    });
  }

  function onInvalid(errors: any) {
    void errors;
  }

  useEffect(() => {
    if (settingVisible && !isEmpty(data)) {
      setSelectedSource(
        normalizeChatConfigSource(role, data.chat_config_source),
      );
    }
  }, [data, role, settingVisible]);

  useEffect(() => {
    if (!settingVisible || isEmpty(data)) {
      return;
    }

    const scopedConfig = resolveChatConfigForSource({
      source: selectedSource,
      platformConfig: platformChatConfig?.config,
      personalConfig: personalChatConfig?.config,
    });
    form.reset(buildFormValues(data, scopedConfig) as FormSchemaType);
  }, [
    buildFormValues,
    data,
    form,
    personalChatConfig?.config,
    platformChatConfig?.config,
    selectedSource,
    settingVisible,
  ]);

  const handleConfigSourceChange = useCallback(
    (source?: string) => {
      const nextSource = normalizeChatConfigSource(role, source);
      setSelectedSource(nextSource);
      const scopedConfig = resolveChatConfigForSource({
        source: nextSource,
        platformConfig: platformChatConfig?.config,
        personalConfig: personalChatConfig?.config,
      });
      if (!isEmpty(data)) {
        form.reset(buildFormValues(data, scopedConfig) as FormSchemaType);
      }
    },
    [
      buildFormValues,
      data,
      form,
      personalChatConfig?.config,
      platformChatConfig?.config,
      role,
    ],
  );

  useEffect(() => {
    if (!settingVisible || isEmpty(data)) {
      return;
    }

    const currentPromptConfig = form.getValues('prompt_config');
    const nextPromptConfig = normalizePromptConfigForDatasetIds(
      currentPromptConfig,
      watchedDatasetIds ?? [],
      t('chat.systemInitialValue'),
    );

    if (!isEqual(currentPromptConfig, nextPromptConfig)) {
      form.setValue('prompt_config', nextPromptConfig, {
        shouldDirty: true,
        shouldValidate: true,
      });
    }
  }, [data, form, settingVisible, t, watchedDatasetIds]);

  return (
    <>
      {role === 'common'
        ? null
        : settingVisible || (
            <div className="p-5">
              <Button
                onClick={switchSettingVisible}
                disabled={!hasSingleChatBox}
                variant={'ghost'}
                size="icon-sm"
                data-testid="chat-settings"
              >
                <LucideSettings />
              </Button>
            </div>
          )}

      <section
        data-testid="chat-detail-settings"
        className={cn(
          'transition-[width] ease-out duration-300 flex-shrink-0 flex flex-col overflow-hidden',
          settingVisible ? 'w-[440px]' : 'w-0',
        )}
      >
        {settingVisible && (
          <>
            <div className="p-5 pb-2 flex justify-between items-center text-base">
              {t('chat.chatSetting')}

              <Button
                variant="transparent"
                size="icon-sm"
                className="border-0"
                onClick={switchSettingVisible}
                data-testid="chat-detail-settings-close"
              >
                <LucidePanelRightClose
                  className="size-4 cursor-pointer"
                  onClick={switchSettingVisible}
                />
              </Button>
            </div>

            <Form {...form}>
              <form
                onSubmit={form.handleSubmit(onSubmit, onInvalid)}
                className="flex-1 flex flex-col min-h-0"
              >
                {canUsePersonal && (
                  <div className="px-5 pt-3">
                    <div className="mb-2 text-xs text-text-secondary">
                      配置来源
                    </div>
                    <RAGFlowSelect
                      value={selectedSource}
                      onChange={handleConfigSourceChange}
                      options={sourceOptions}
                      triggerTestId="chat-config-source"
                    />
                  </div>
                )}

                <fieldset
                  disabled={!canEditSelectedSource}
                  className="flex-1 flex flex-col min-h-0 border-0 p-0 m-0 disabled:opacity-75"
                >
                  <ScrollArea viewportClassName="[&>div]:!block">
                    <section className="p-5 space-y-6 overflow-auto flex-1 min-h-0">
                      <ChatBasicSetting></ChatBasicSetting>
                      <Separator />
                      <ChatPromptEngine></ChatPromptEngine>
                      <Separator />
                      <ChatModelSettings></ChatModelSettings>
                    </section>
                  </ScrollArea>
                </fieldset>

                <div className="p-5 pt-4 space-x-5 text-right">
                  <Button
                    variant={'outline'}
                    onClick={switchSettingVisible}
                    data-testid="chat-detail-settings-cancel"
                  >
                    {t('chat.cancel')}
                  </Button>
                  <SavingButton
                    loading={loading || settingConfigLoading}
                  ></SavingButton>
                </div>
              </form>
            </Form>
          </>
        )}
      </section>
    </>
  );
}
