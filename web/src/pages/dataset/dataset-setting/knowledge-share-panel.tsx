import { SelectWithSearch } from '@/components/originui/select-with-search';
import { Button, ButtonLoading } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import { Input } from '@/components/ui/input';
import {
  useFetchKnowledgeAcl,
  useFetchKnowledgeShareOptions,
  useSaveKnowledgeAcl,
} from '@/hooks/use-knowledge-request';
import {
  IKnowledgeAclItem,
  KnowledgeAclTargetType,
} from '@/interfaces/database/dataset';
import { Trash2 } from 'lucide-react';
import { useEffect, useMemo, useState } from 'react';

const targetTypeOptions: Array<{
  label: string;
  value: KnowledgeAclTargetType;
}> = [
  { label: '角色', value: 'role' },
  { label: '部门', value: 'dept' },
  { label: '人员', value: 'user' },
];

const targetTypeLabel: Record<KnowledgeAclTargetType, string> = {
  role: '角色',
  dept: '部门',
  user: '人员',
};

export function KnowledgeSharePanel() {
  const [targetType, setTargetType] = useState<KnowledgeAclTargetType>('role');
  const [keyword, setKeyword] = useState('');
  const [selectedId, setSelectedId] = useState('');
  const [items, setItems] = useState<IKnowledgeAclItem[]>([]);
  const [includeChildren, setIncludeChildren] = useState(false);
  const { data: acl } = useFetchKnowledgeAcl();
  const { data: optionsData } = useFetchKnowledgeShareOptions(
    targetType,
    keyword,
  );
  const { saveKnowledgeAcl, loading } = useSaveKnowledgeAcl();

  useEffect(() => {
    setItems(acl);
  }, [acl]);

  const options = useMemo(
    () =>
      optionsData.items.map((item) => ({
        label: item.description
          ? `${item.label} (${item.description})`
          : item.label,
        value: item.id,
      })),
    [optionsData.items],
  );

  const handleAdd = () => {
    const selected = optionsData.items.find((item) => item.id === selectedId);
    if (!selected) {
      return;
    }
    const nextItem: IKnowledgeAclItem = {
      target_type: targetType,
      target_id: selected.id,
      target_name: selected.label,
      include_children: targetType === 'dept' ? includeChildren : false,
      access_level: 'viewer',
    };
    setItems((prev) => {
      const exists = prev.some(
        (item) =>
          item.target_type === nextItem.target_type &&
          item.target_id === nextItem.target_id &&
          !!item.include_children === !!nextItem.include_children,
      );
      return exists ? prev : [...prev, nextItem];
    });
    setSelectedId('');
    setIncludeChildren(false);
  };

  const handleRemove = (index: number) => {
    setItems((prev) => prev.filter((_, idx) => idx !== index));
  };

  return (
    <section className="space-y-3">
      <div className="text-sm font-medium text-text-primary">分享/可见范围</div>
      <div className="grid grid-cols-[120px_1fr_160px_auto] gap-2 items-center">
        <SelectWithSearch
          value={targetType}
          onChange={(value) => {
            setTargetType(value as KnowledgeAclTargetType);
            setSelectedId('');
            setIncludeChildren(false);
          }}
          options={targetTypeOptions}
          triggerClassName="w-full"
        />
        <Input
          value={keyword}
          onChange={(event) => setKeyword(event.target.value)}
          placeholder="搜索"
        />
        <SelectWithSearch
          value={selectedId}
          onChange={setSelectedId}
          options={options}
          triggerClassName="w-full"
          placeholder="选择对象"
        />
        <Button type="button" onClick={handleAdd} disabled={!selectedId}>
          添加
        </Button>
      </div>
      {targetType === 'dept' && (
        <label className="flex items-center gap-2 text-sm text-text-secondary">
          <Checkbox
            checked={includeChildren}
            onCheckedChange={(checked) => setIncludeChildren(checked === true)}
          />
          包含下级部门
        </label>
      )}
      <div className="space-y-2">
        {items.map((item, index) => (
          <div
            key={`${item.target_type}-${item.target_id}-${item.include_children}-${index}`}
            className="flex items-center justify-between rounded-md border border-border px-3 py-2 text-sm"
          >
            <div className="min-w-0">
              <span className="text-text-secondary mr-2">
                {targetTypeLabel[item.target_type]}
              </span>
              <span className="text-text-primary">
                {item.target_name || item.target_id}
              </span>
              {item.target_type === 'dept' && item.include_children && (
                <span className="ml-2 text-text-secondary">含下级</span>
              )}
            </div>
            <Button
              type="button"
              size="icon-xs"
              variant="ghost"
              onClick={() => handleRemove(index)}
            >
              <Trash2 className="size-[1em]" />
            </Button>
          </div>
        ))}
      </div>
      <div className="text-right">
        <ButtonLoading
          type="button"
          loading={loading}
          onClick={() => saveKnowledgeAcl(items)}
        >
          保存可见范围
        </ButtonLoading>
      </div>
    </section>
  );
}
