import { SelectWithSearch } from '@/components/originui/select-with-search';
import { Button, ButtonLoading } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { Textarea } from '@/components/ui/textarea';
import {
  decideKnowledgebaseApprovalRequest,
  getKnowledgebaseApprovalReviewers,
  listKbShareOptions,
  listKnowledgebaseApprovalRequests,
  listMyKnowledgebaseApprovalSubmissions,
  resubmitKnowledgebaseApprovalRequest,
  saveKnowledgebaseApprovalReviewers,
  withdrawKnowledgebaseApprovalRequest,
} from '@/services/knowledge-service';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Check, RotateCcw, Trash2, X } from 'lucide-react';
import { useEffect, useMemo, useState } from 'react';

type Scope = {
  department_id: string;
  department_name: string;
  include_children: boolean;
};

type Reviewer = {
  id?: string;
  ruoyi_user_id: string;
  name: string;
  enabled: boolean;
  own_department_name?: string;
  department_scopes: Scope[];
};

type ApprovalRequest = {
  id: string;
  resource_type: 'dataset' | 'document';
  resource_id: string;
  department_name?: string;
  submitter_name?: string;
  status: string;
  reason?: string;
  reviewer_name?: string;
  create_time?: number;
};

const statusLabel: Record<string, string> = {
  pending: '待审批',
  approved: '已通过',
  rejected: '已驳回',
  withdrawn: '已撤回',
};

function RequestList({
  items,
  canReview,
  onApprove,
  onReject,
  onWithdraw,
  onResubmit,
}: {
  items: ApprovalRequest[];
  canReview?: boolean;
  onApprove?: (id: string) => void;
  onReject?: (id: string) => void;
  onWithdraw?: (id: string) => void;
  onResubmit?: (id: string) => void;
}) {
  if (!items.length) {
    return (
      <div className="py-10 text-center text-sm text-text-secondary">
        暂无审批记录
      </div>
    );
  }
  return (
    <div className="space-y-2 max-h-[420px] overflow-y-auto">
      {items.map((item) => (
        <div
          key={item.id}
          className="border border-border rounded-md px-3 py-2 text-sm"
        >
          <div className="flex items-center justify-between gap-3">
            <div className="font-medium">
              {item.resource_type === 'dataset' ? '知识库创建' : '文件上传'}
            </div>
            <span className="text-text-secondary">
              {statusLabel[item.status] || item.status}
            </span>
          </div>
          <div className="mt-1 text-text-secondary">
            提交人：{item.submitter_name || '-'}，部门：
            {item.department_name || '-'}
          </div>
          {item.reason && (
            <div className="mt-1 text-state-error">原因：{item.reason}</div>
          )}
          <div className="mt-2 flex justify-end gap-2">
            {canReview && item.status === 'pending' && (
              <>
                <Button size="sm" onClick={() => onApprove?.(item.id)}>
                  <Check />
                  通过
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => onReject?.(item.id)}
                >
                  <X />
                  驳回
                </Button>
              </>
            )}
            {!canReview && item.status === 'pending' && (
              <Button
                size="sm"
                variant="outline"
                onClick={() => onWithdraw?.(item.id)}
              >
                撤回
              </Button>
            )}
            {!canReview &&
              (item.status === 'rejected' || item.status === 'withdrawn') && (
                <Button size="sm" onClick={() => onResubmit?.(item.id)}>
                  <RotateCcw />
                  再次提交
                </Button>
              )}
          </div>
        </div>
      ))}
    </div>
  );
}

function ReviewerConfiguration() {
  const queryClient = useQueryClient();
  const [reviewers, setReviewers] = useState<Reviewer[]>([]);
  const [selectedReviewer, setSelectedReviewer] = useState('');
  const [departmentSelections, setDepartmentSelections] = useState<
    Record<string, string>
  >({});
  const [includeChildren, setIncludeChildren] = useState<
    Record<string, boolean>
  >({});
  const { data: configuration } = useQuery({
    queryKey: ['knowledgebase-approval-reviewers'],
    queryFn: async () => (await getKnowledgebaseApprovalReviewers()).data?.data,
  });
  const { data: users } = useQuery({
    queryKey: ['knowledgebase-approval-users'],
    queryFn: async () =>
      (await listKbShareOptions({ type: 'user', page_size: 100 })).data?.data,
  });
  const { data: departments } = useQuery({
    queryKey: ['knowledgebase-approval-departments'],
    queryFn: async () =>
      (await listKbShareOptions({ type: 'dept', page_size: 100 })).data?.data,
  });

  useEffect(() => {
    setReviewers(configuration?.items || []);
  }, [configuration]);

  const userOptions = useMemo(
    () =>
      (users?.items || []).map((item: any) => ({
        label: item.label,
        value: item.id,
      })),
    [users],
  );
  const departmentOptions = useMemo(
    () =>
      (departments?.items || []).map((item: any) => ({
        label: item.label,
        value: item.id,
      })),
    [departments],
  );
  const saveMutation = useMutation({
    mutationFn: (items: Reviewer[]) =>
      saveKnowledgebaseApprovalReviewers(items),
    onSuccess: () =>
      queryClient.invalidateQueries({
        queryKey: ['knowledgebase-approval-reviewers'],
      }),
  });

  const addReviewer = () => {
    const selected = (users?.items || []).find(
      (item: any) => item.id === selectedReviewer,
    );
    if (
      !selected ||
      reviewers.some((item) => item.ruoyi_user_id === selected.id)
    )
      return;
    setReviewers((items) => [
      ...items,
      {
        ruoyi_user_id: selected.id,
        name: selected.label,
        enabled: true,
        department_scopes: [],
      },
    ]);
    setSelectedReviewer('');
  };
  const addScope = (reviewerId: string) => {
    const departmentId = departmentSelections[reviewerId];
    const selected = (departments?.items || []).find(
      (item: any) => item.id === departmentId,
    );
    if (!selected) return;
    setReviewers((items) =>
      items.map((item) => {
        if (
          item.ruoyi_user_id !== reviewerId ||
          item.department_scopes.some(
            (scope) => scope.department_id === selected.id,
          )
        )
          return item;
        return {
          ...item,
          department_scopes: [
            ...item.department_scopes,
            {
              department_id: selected.id,
              department_name: selected.label,
              include_children: !!includeChildren[reviewerId],
            },
          ],
        };
      }),
    );
    setDepartmentSelections((values) => ({ ...values, [reviewerId]: '' }));
    setIncludeChildren((values) => ({ ...values, [reviewerId]: false }));
  };

  return (
    <div className="space-y-4">
      <div className="rounded-md bg-bg-card px-3 py-2 text-sm text-text-secondary">
        配置管理员：
        {(configuration?.config_admins || [])
          .map((item: any) => item.name)
          .join('、') || '暂无'}
        。审批人默认可审批其当前部门，下面可补充其他部门范围。
      </div>
      <div className="flex gap-2">
        <SelectWithSearch
          value={selectedReviewer}
          onChange={setSelectedReviewer}
          options={userOptions}
          placeholder="选择审批人"
          triggerClassName="flex-1"
        />
        <Button
          type="button"
          onClick={addReviewer}
          disabled={!selectedReviewer}
        >
          添加审批人
        </Button>
      </div>
      <div className="space-y-3 max-h-[350px] overflow-y-auto">
        {reviewers.map((reviewer) => (
          <div
            key={reviewer.ruoyi_user_id}
            className="rounded-md border border-border p-3"
          >
            <div className="flex items-center justify-between">
              <div className="font-medium">{reviewer.name}</div>
              <div className="flex items-center gap-3 text-sm text-text-secondary">
                启用
                <Checkbox
                  checked={reviewer.enabled}
                  onCheckedChange={(checked) =>
                    setReviewers((items) =>
                      items.map((item) =>
                        item.ruoyi_user_id === reviewer.ruoyi_user_id
                          ? { ...item, enabled: checked === true }
                          : item,
                      ),
                    )
                  }
                />
                <Button
                  size="icon-xs"
                  variant="ghost"
                  onClick={() =>
                    setReviewers((items) =>
                      items.filter(
                        (item) => item.ruoyi_user_id !== reviewer.ruoyi_user_id,
                      ),
                    )
                  }
                >
                  <Trash2 />
                </Button>
              </div>
            </div>
            <div className="mt-1 text-xs text-text-secondary">
              本人部门：{reviewer.own_department_name || '首次登录后自动识别'}
            </div>
            <div className="mt-3 flex gap-2">
              <SelectWithSearch
                value={departmentSelections[reviewer.ruoyi_user_id] || ''}
                onChange={(value) =>
                  setDepartmentSelections((values) => ({
                    ...values,
                    [reviewer.ruoyi_user_id]: value,
                  }))
                }
                options={departmentOptions}
                placeholder="补充审批部门"
                triggerClassName="flex-1"
              />
              <label className="flex items-center gap-1 whitespace-nowrap text-xs">
                <Checkbox
                  checked={!!includeChildren[reviewer.ruoyi_user_id]}
                  onCheckedChange={(checked) =>
                    setIncludeChildren((values) => ({
                      ...values,
                      [reviewer.ruoyi_user_id]: checked === true,
                    }))
                  }
                />
                含下级
              </label>
              <Button
                type="button"
                variant="outline"
                onClick={() => addScope(reviewer.ruoyi_user_id)}
              >
                添加
              </Button>
            </div>
            <div className="mt-2 flex flex-wrap gap-2">
              {reviewer.department_scopes.map((scope) => (
                <span
                  key={scope.department_id}
                  className="inline-flex items-center gap-1 rounded-sm bg-bg-card px-2 py-1 text-xs"
                >
                  {scope.department_name}
                  {scope.include_children ? '（含下级）' : ''}
                  <button
                    type="button"
                    aria-label="删除部门范围"
                    onClick={() =>
                      setReviewers((items) =>
                        items.map((item) =>
                          item.ruoyi_user_id === reviewer.ruoyi_user_id
                            ? {
                                ...item,
                                department_scopes:
                                  item.department_scopes.filter(
                                    (entry) =>
                                      entry.department_id !==
                                      scope.department_id,
                                  ),
                              }
                            : item,
                        ),
                      )
                    }
                  >
                    <X className="size-3" />
                  </button>
                </span>
              ))}
            </div>
          </div>
        ))}
      </div>
      <div className="flex justify-end">
        <ButtonLoading
          loading={saveMutation.isPending}
          onClick={() => saveMutation.mutate(reviewers)}
        >
          保存审批配置
        </ButtonLoading>
      </div>
    </div>
  );
}

export function KnowledgebaseApprovalDialog({
  open,
  onOpenChange,
  canManage,
  canReview,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  canManage: boolean;
  canReview: boolean;
}) {
  const queryClient = useQueryClient();
  const [rejectingRequestId, setRejectingRequestId] = useState<string>();
  const [rejectReason, setRejectReason] = useState('');
  const { data: reviewData } = useQuery({
    queryKey: ['knowledgebase-approval-requests'],
    enabled: open && canReview,
    queryFn: async () =>
      (await listKnowledgebaseApprovalRequests({ status: 'pending' })).data
        ?.data,
  });
  const { data: submittedData } = useQuery({
    queryKey: ['knowledgebase-approval-my-submissions'],
    enabled: open,
    queryFn: async () =>
      (await listMyKnowledgebaseApprovalSubmissions()).data?.data,
  });
  const refresh = () => {
    queryClient.invalidateQueries({
      queryKey: ['knowledgebase-approval-requests'],
    });
    queryClient.invalidateQueries({
      queryKey: ['knowledgebase-approval-my-submissions'],
    });
    queryClient.invalidateQueries({ queryKey: ['fetchKnowledgeList'] });
  };
  const decide = async (requestId: string, approved: boolean, reason = '') => {
    await decideKnowledgebaseApprovalRequest(requestId, approved, reason);
    refresh();
  };
  const submitReject = async () => {
    if (!rejectingRequestId || !rejectReason.trim()) return;
    await decide(rejectingRequestId, false, rejectReason.trim());
    setRejectingRequestId(undefined);
    setRejectReason('');
  };
  const withdraw = async (requestId: string) => {
    await withdrawKnowledgebaseApprovalRequest(requestId);
    refresh();
  };
  const resubmit = async (requestId: string) => {
    await resubmitKnowledgebaseApprovalRequest(requestId);
    refresh();
  };
  const defaultTab = canReview ? 'pending' : 'submitted';

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-3xl max-h-[85vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>知识库审批</DialogTitle>
        </DialogHeader>
        <Tabs defaultValue={defaultTab}>
          <TabsList>
            {canReview && <TabsTrigger value="pending">待我审批</TabsTrigger>}
            <TabsTrigger value="submitted">我的提交</TabsTrigger>
            {canManage && (
              <TabsTrigger value="configuration">审批配置</TabsTrigger>
            )}
          </TabsList>
          {canReview && (
            <TabsContent value="pending">
              <RequestList
                items={reviewData?.items || []}
                canReview
                onApprove={(id) => decide(id, true)}
                onReject={setRejectingRequestId}
              />
            </TabsContent>
          )}
          <TabsContent value="submitted">
            <RequestList
              items={submittedData?.items || []}
              onWithdraw={withdraw}
              onResubmit={resubmit}
            />
          </TabsContent>
          {canManage && (
            <TabsContent value="configuration">
              <ReviewerConfiguration />
            </TabsContent>
          )}
        </Tabs>
        <Dialog
          open={Boolean(rejectingRequestId)}
          onOpenChange={(isOpen) => {
            if (!isOpen) {
              setRejectingRequestId(undefined);
              setRejectReason('');
            }
          }}
        >
          <DialogContent className="max-w-md">
            <DialogHeader>
              <DialogTitle>驳回审批</DialogTitle>
            </DialogHeader>
            <Textarea
              value={rejectReason}
              onChange={(event) => setRejectReason(event.target.value)}
              placeholder="请填写驳回原因"
              maxLength={500}
            />
            <div className="flex justify-end gap-2">
              <Button
                variant="outline"
                onClick={() => {
                  setRejectingRequestId(undefined);
                  setRejectReason('');
                }}
              >
                取消
              </Button>
              <Button disabled={!rejectReason.trim()} onClick={submitReject}>
                确认驳回
              </Button>
            </div>
          </DialogContent>
        </Dialog>
      </DialogContent>
    </Dialog>
  );
}
