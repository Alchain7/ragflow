import { SelectWithSearch } from '@/components/originui/select-with-search';
import { RAGFlowFormItem } from '@/components/ragflow-form';
import { useFetchKnowledgeCategories } from '@/hooks/use-knowledge-request';
import { useMemo } from 'react';

export function KnowledgeCategorySelect({
  horizontal = false,
  disabled = false,
}: {
  horizontal?: boolean;
  disabled?: boolean;
}) {
  const { data } = useFetchKnowledgeCategories();
  const options = useMemo(
    () =>
      data.map((item) => ({
        label: item.label,
        value: item.value,
      })),
    [data],
  );

  return (
    <RAGFlowFormItem name="category" label="分类" horizontal={horizontal}>
      <SelectWithSearch
        options={options}
        allowClear
        disabled={disabled}
        triggerClassName="w-full"
        placeholder="请选择分类"
      />
    </RAGFlowFormItem>
  );
}
