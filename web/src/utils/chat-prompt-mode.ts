import type { PromptConfig } from '@/interfaces/database/chat';

export const GENERAL_CHAT_SYSTEM_PROMPT =
  "You are a helpful AI assistant. Answer the user's question directly and clearly. Use the conversation history when it is relevant.";

type NormalizedPromptConfig = PromptConfig & { tts: boolean };

const KNOWLEDGE_PARAMETER = { key: 'knowledge', optional: false };

function hasSelectedDatasets(datasetIds?: string[]) {
  return Array.isArray(datasetIds) && datasetIds.some(Boolean);
}

function hasKnowledgePlaceholder(system?: string) {
  return (system ?? '').includes('{knowledge}');
}

function hasKnowledgeParameter(parameters?: Array<{ key: string }>) {
  return (parameters ?? []).some((parameter) => parameter?.key === 'knowledge');
}

function withoutKnowledgeParameter(parameters?: PromptConfig['parameters']) {
  return (parameters ?? []).filter(
    (parameter) => parameter?.key !== 'knowledge',
  );
}

function withKnowledgeParameter(parameters?: PromptConfig['parameters']) {
  return [...withoutKnowledgeParameter(parameters), { ...KNOWLEDGE_PARAMETER }];
}

export function buildPromptConfigForDatasetIds(
  datasetIds: string[],
  ragSystemPrompt: string,
  prologue = '',
): NormalizedPromptConfig {
  const hasKnowledge = hasSelectedDatasets(datasetIds);

  return {
    empty_response: '',
    prologue,
    quote: hasKnowledge,
    keyword: false,
    tts: false,
    system: hasKnowledge ? ragSystemPrompt : GENERAL_CHAT_SYSTEM_PROMPT,
    refine_multiturn: false,
    use_kg: false,
    reasoning: false,
    parameters: hasKnowledge ? [{ ...KNOWLEDGE_PARAMETER }] : [],
    toc_enhance: false,
  };
}

export function normalizePromptConfigForDatasetIds(
  promptConfig: Partial<PromptConfig> = {},
  datasetIds: string[],
  ragSystemPrompt: string,
): NormalizedPromptConfig {
  const hasKnowledge = hasSelectedDatasets(datasetIds);
  const nextConfig = {
    empty_response: '',
    prologue: '',
    quote: false,
    keyword: false,
    tts: false,
    system: '',
    refine_multiturn: false,
    use_kg: false,
    reasoning: false,
    parameters: [],
    toc_enhance: false,
    ...promptConfig,
  } as NormalizedPromptConfig;

  if (!hasKnowledge) {
    const staleKnowledgePrompt =
      hasKnowledgePlaceholder(nextConfig.system) ||
      hasKnowledgeParameter(nextConfig.parameters);
    nextConfig.parameters = withoutKnowledgeParameter(nextConfig.parameters);
    nextConfig.empty_response = '';
    nextConfig.quote = false;
    nextConfig.use_kg = false;
    nextConfig.toc_enhance = false;

    if (staleKnowledgePrompt || !nextConfig.system?.trim()) {
      nextConfig.system = GENERAL_CHAT_SYSTEM_PROMPT;
    }

    return nextConfig;
  }

  if (!hasKnowledgePlaceholder(nextConfig.system)) {
    nextConfig.system = ragSystemPrompt;
  }
  nextConfig.parameters = withKnowledgeParameter(nextConfig.parameters);
  nextConfig.quote = true;

  return nextConfig;
}
