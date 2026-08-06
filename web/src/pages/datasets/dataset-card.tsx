import { HomeCard } from '@/components/home-card';
import { MoreButton } from '@/components/more-button';
import { SharedBadge } from '@/components/shared-badge';
import { Badge } from '@/components/ui/badge';
import { Card, CardContent } from '@/components/ui/card';
import { useNavigatePage } from '@/hooks/logic-hooks/navigate-hooks';
import { IDataset } from '@/interfaces/database/dataset';
import { t } from 'i18next';
import { ChevronRight } from 'lucide-react';
import { DatasetDropdown } from './dataset-dropdown';
import { useRenameDataset } from './use-rename-dataset';

export type DatasetCardProps = {
  dataset: IDataset;
} & Pick<ReturnType<typeof useRenameDataset>, 'showDatasetRenameModal'>;

export function DatasetCard({
  dataset,
  showDatasetRenameModal,
}: DatasetCardProps) {
  const { navigateToDataset } = useNavigatePage();
  const approvalLabel = {
    pending: '待审批',
    approved: '已通过',
    rejected: '已驳回',
    withdrawn: '已撤回',
  }[dataset.approval_status || 'approved'];

  return (
    <HomeCard
      data={{
        ...dataset,
        description:
          dataset.description ||
          `${dataset.document_count} ${t('knowledgeDetails.files')}`,
      }}
      moreDropdown={
        dataset.readonly ? null : (
          <DatasetDropdown
            showDatasetRenameModal={showDatasetRenameModal}
            dataset={dataset}
          >
            <MoreButton></MoreButton>
          </DatasetDropdown>
        )
      }
      sharedBadge={<SharedBadge>{dataset.nickname}</SharedBadge>}
      extra={
        <div className="flex flex-wrap gap-1.5">
          {dataset.category_label && (
            <Badge variant="secondary" className="w-fit">
              {dataset.category_label}
            </Badge>
          )}
          <Badge variant="secondary" className="w-fit">
            {approvalLabel}
          </Badge>
          <span className="text-xs text-text-secondary self-center">
            创建人：{dataset.nickname || dataset.creator_name || '-'}
          </span>
          <span className="text-xs text-text-secondary self-center">
            向量模型：{dataset.embedding_model || '-'}
          </span>
        </div>
      }
      onClick={navigateToDataset(dataset.id)}
    />
  );
}

export function SeeAllCard() {
  const { navigateToDatasetList } = useNavigatePage();

  return (
    <Card
      className="w-full flex-none h-full cursor-pointer"
      onClick={() => navigateToDatasetList({ isCreate: false })}
    >
      <CardContent className="p-2.5 pt-1 w-full h-full flex items-center justify-center gap-1.5 text-text-secondary">
        {t('common.seeAll')} <ChevronRight className="size-4" />
      </CardContent>
    </Card>
  );
}
