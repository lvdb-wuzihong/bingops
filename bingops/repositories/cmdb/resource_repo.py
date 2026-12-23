"""CMDB 资源实例数据访问层（v2 动态模型）。"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import String, cast, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from bingops.models.cmdb.model import CmdbModel
from bingops.models.cmdb.resource import CmdbResource
from bingops.models.cmdb.tag import CmdbResourceTag


def _json_value_like(value: str) -> str:
    """动态字段值 → JSON 序列化文本的 LIKE 模式。

    带双引号边界保证精确等值语义（子串不误报，如 10.0.0.5 不命中
    10.0.0.50——值结尾必须是引号）；LIKE 通配符按 PG 默认反斜杠转义，
    输入中的双引号剥离（JSON 文本中引号只作结构边界）。
    """
    safe = (
        value.replace("\\", "\\\\")
        .replace("%", "\\%")
        .replace("_", "\\_")
        .replace('"', "")
    )
    return f'%"{safe}"%'


class CmdbResourceRepo:
    """CMDB 资源实例 Repository。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_id(self, resource_id: int) -> CmdbResource | None:
        result = await self._session.execute(
            select(CmdbResource).where(
                CmdbResource.id == resource_id,
                CmdbResource.deleted_at.is_(None),
            )
        )
        return result.scalar_one_or_none()

    async def find_by_name_and_zone(
        self, model_id: int, provider: str, name: str, zone: str, cloud_account: str,
    ) -> CmdbResource | None:
        """按 name+zone+账号查（GCP disk users URL 解析出的实例名+zone 匹配 compute）。"""
        result = await self._session.execute(
            select(CmdbResource).where(
                CmdbResource.model_id == model_id,
                CmdbResource.provider == provider,
                CmdbResource.name == name,
                CmdbResource.zone == zone,
                CmdbResource.cloud_account == cloud_account,
                CmdbResource.deleted_at.is_(None),
            )
        )
        return result.scalars().first()

    async def list_by_ids(self, resource_ids: list[int]) -> list[CmdbResource]:
        """按 ID 集合批量查资源（排除软删；拓扑子图节点装载用）。"""
        if not resource_ids:
            return []
        result = await self._session.execute(
            select(CmdbResource).where(
                CmdbResource.id.in_(resource_ids),
                CmdbResource.deleted_at.is_(None),
            )
        )
        return list(result.scalars().all())

    async def list_alive_by_model(self, model_id: int) -> list[CmdbResource]:
        """某模型全部未软删资源（CSI 桥接反向孤儿认领遍历用，量级小）。"""
        result = await self._session.execute(
            select(CmdbResource).where(
                CmdbResource.model_id == model_id,
                CmdbResource.deleted_at.is_(None),
            )
        )
        return list(result.scalars().all())

    async def list_sd_hosts(
        self,
        *,
        model_codes: list[str],
        statuses: list[str],
        region: str | None = None,
    ) -> list[tuple[CmdbResource, str]]:
        """服务发现用主机资源（联模型取 code；非软删 + 指定运行态 + IP 非空）。

        按 id 升序稳定排序，保证每次快照输出顺序一致（便于 diff 调试）。
        """
        ip_expr = func.coalesce(
            CmdbResource.fields["private_ip"].astext,
            CmdbResource.fields["internal_ip"].astext,
            CmdbResource.fields["ip"].astext,
        )
        query = (
            select(CmdbResource, CmdbModel.code)
            .join(CmdbModel, CmdbResource.model_id == CmdbModel.id)
            .where(
                CmdbModel.code.in_(model_codes),
                CmdbResource.deleted_at.is_(None),
                CmdbResource.status.in_(statuses),
                ip_expr.isnot(None),
            )
            .order_by(CmdbResource.id.asc())
        )
        if region:
            query = query.where(CmdbResource.region == region)
        result = await self._session.execute(query)
        return [(res, code) for res, code in result.all()]

    async def list_alive_by_model_codes(self, model_codes: list[str]) -> list[CmdbResource]:
        """一组模型 code 下全部未软删资源（SD 寻祖用：vpc 类实例 id → provider_id 映射）。"""
        result = await self._session.execute(
            select(CmdbResource)
            .join(CmdbModel, CmdbResource.model_id == CmdbModel.id)
            .where(CmdbModel.code.in_(model_codes), CmdbResource.deleted_at.is_(None))
        )
        return list(result.scalars().all())

    async def get_by_provider_id(
        self,
        model_id: int,
        provider: str,
        provider_id: str,
        cloud_account: str,
        include_deleted: bool = False,
    ) -> CmdbResource | None:
        """根据云厂商 ID 查询资源（用于去重/幂等）。

        Args:
            include_deleted: 是否包含软删除记录（upsert 复活路径需要，
                否则同名重建会撞 provider_id 唯一约束）。
        """
        stmt = select(CmdbResource).where(
            CmdbResource.model_id == model_id,
            CmdbResource.provider == provider,
            CmdbResource.provider_id == provider_id,
            CmdbResource.cloud_account == cloud_account,
        )
        if not include_deleted:
            stmt = stmt.where(CmdbResource.deleted_at.is_(None))
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def find_by_provider_id(
        self,
        model_id: int,
        provider_id: str,
        cloud_account: str,
    ) -> CmdbResource | None:
        """按 (model_id, provider_id, cloud_account) 查找，不过滤 provider。

        用于 k8s_cluster 这类 provider 本身是待解析结果的场景
        （集群实例是厂商的唯一事实源，不能拿厂商反查）。
        """
        result = await self._session.execute(
            select(CmdbResource).where(
                CmdbResource.model_id == model_id,
                CmdbResource.provider_id == provider_id,
                CmdbResource.cloud_account == cloud_account,
            )
        )
        return result.scalar_one_or_none()

    async def list_resources(
        self,
        *,
        model_id: int | None = None,
        provider: str | None = None,
        status: str | None = None,
        cloud_account: str | None = None,
        region: str | None = None,
        keyword: str | None = None,
        field_value: str | None = None,
        field_key: str | None = None,
        exact: bool = False,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[CmdbResource], int]:
        """分页查询资源实例列表（exact=True 时 keyword 为名称等值而非模糊）。"""
        query = select(CmdbResource).where(CmdbResource.deleted_at.is_(None))
        count_query = select(CmdbResource.id).where(CmdbResource.deleted_at.is_(None))

        if model_id:
            query = query.where(CmdbResource.model_id == model_id)
            count_query = count_query.where(CmdbResource.model_id == model_id)
        if provider:
            query = query.where(CmdbResource.provider == provider)
            count_query = count_query.where(CmdbResource.provider == provider)
        if status:
            query = query.where(CmdbResource.status == status)
            count_query = count_query.where(CmdbResource.status == status)
        if cloud_account:
            query = query.where(CmdbResource.cloud_account == cloud_account)
            count_query = count_query.where(CmdbResource.cloud_account == cloud_account)
        if region:
            query = query.where(CmdbResource.region == region)
            count_query = count_query.where(CmdbResource.region == region)
        if keyword:
            if exact:
                # 精确匹配：名称等值（全局搜索的精确开关）
                kw_filter = CmdbResource.name == keyword
            else:
                like_pattern = f"%{keyword}%"
                kw_filter = or_(
                    CmdbResource.name.ilike(like_pattern),
                    CmdbResource.provider_id.ilike(like_pattern),
                )
            query = query.where(kw_filter)
            count_query = count_query.where(kw_filter)
        if field_key and field_value:
            # 指定字段等值查（如按 vpc_id 筛主机、按环境筛机器）：比全字段模糊匹配
            # 准确，且走 JSONB 路径等值，不会把别的字段值误当命中
            fv_filter = CmdbResource.fields[field_key].astext == field_value
            query = query.where(fv_filter)
            count_query = count_query.where(fv_filter)
        elif field_value:
            # 动态字段值精确检索（agent 排障主路径：IP/连接地址/实例 ID → 资源）。
            # JSON 序列化文本中字符串值带双引号边界，"10.0.0.5" 不会误报 "10.0.0.50"；
            # 嵌套数组/对象内的值同样命中。fields::text 无法用 GIN 索引，全表扫描——
            # 万级资源量级可接受，十万级再考虑表达式 trigram 索引。
            pattern = _json_value_like(field_value)
            fv_filter = CmdbResource.fields.cast(String).like(pattern)
            query = query.where(fv_filter)
            count_query = count_query.where(fv_filter)

        total_result = await self._session.execute(
            select(func.count()).select_from(count_query.subquery())
        )
        total = total_result.scalar() or 0

        query = query.order_by(CmdbResource.created_at.desc())
        query = query.offset((page - 1) * page_size).limit(page_size)
        result = await self._session.execute(query)
        resources = list(result.scalars().all())

        return resources, total

    async def find_by_name(
        self,
        model_id: int,
        cloud_account: str,
        name: str,
        namespace: str | None = None,
    ) -> CmdbResource | None:
        """按模型 + 集群 + 名称（可选 fields.namespace）定位资源，关系重建用。"""
        query = select(CmdbResource).where(
            CmdbResource.model_id == model_id,
            CmdbResource.cloud_account == cloud_account,
            CmdbResource.name == name,
            CmdbResource.deleted_at.is_(None),
        )
        if namespace is not None:
            query = query.where(CmdbResource.fields["namespace"].astext == namespace)
        result = await self._session.execute(query)
        return result.scalars().first()

    async def find_by_provider_id_any_account(
        self, model_id: int, provider: str, provider_id: str,
    ) -> CmdbResource | None:
        """跨账号按 provider_id 查（K8s 节点→云主机桥接：节点侧不知云账号）。"""
        result = await self._session.execute(
            select(CmdbResource).where(
                CmdbResource.model_id == model_id,
                CmdbResource.provider == provider,
                CmdbResource.provider_id == provider_id,
                CmdbResource.deleted_at.is_(None),
            )
        )
        return result.scalars().first()

    async def find_by_provider_id_any_provider(
        self, model_id: int, provider_id: str, cloud_account: str,
    ) -> CmdbResource | None:
        """不按 provider 过滤的 provider_id 查找（K8s 层级边建边用）。

        子资源继承集群托管厂商 provider（ACK=aliyun / GKE=gcp / 自建=k8s），
        硬编码 provider 会漏匹配；provider_id 带集群前缀 + cloud_account
        在同模型内已唯一。
        """
        result = await self._session.execute(
            select(CmdbResource).where(
                CmdbResource.model_id == model_id,
                CmdbResource.provider_id == provider_id,
                CmdbResource.cloud_account == cloud_account,
                CmdbResource.deleted_at.is_(None),
            )
        )
        return result.scalars().first()

    async def find_by_name_any_account(
        self, model_id: int, provider: str, name: str,
    ) -> CmdbResource | None:
        """跨账号按 name 查（GKE providerID 解析出的是实例名而非数字 ID）。"""
        result = await self._session.execute(
            select(CmdbResource).where(
                CmdbResource.model_id == model_id,
                CmdbResource.provider == provider,
                CmdbResource.name == name,
                CmdbResource.deleted_at.is_(None),
            )
        )
        return result.scalars().first()

    async def list_by_field_value(
        self, model_id: int, provider: str, field_code: str, value: str,
    ) -> list[CmdbResource]:
        """按 fields JSONB 字段值查（internal_ip/private_ip 等桥接匹配）。"""
        result = await self._session.execute(
            select(CmdbResource).where(
                CmdbResource.model_id == model_id,
                CmdbResource.provider == provider,
                CmdbResource.deleted_at.is_(None),
                CmdbResource.fields[field_code].as_string() == value,
            )
        )
        return list(result.scalars().all())

    async def find_by_field_text(
        self, model_id: int, field_code: str, value: str,
    ) -> CmdbResource | None:
        """按 fields JSONB 键的文本值匹配未软删资源（LB 桥接按 address/dns_name）。"""
        result = await self._session.execute(
            select(CmdbResource).where(
                CmdbResource.model_id == model_id,
                CmdbResource.fields[field_code].astext == value,
                CmdbResource.deleted_at.is_(None),
            )
        )
        return result.scalars().first()

    async def create(self, resource: CmdbResource) -> CmdbResource:
        self._session.add(resource)
        await self._session.flush()
        return resource

    async def update(self, resource: CmdbResource) -> CmdbResource:
        await self._session.flush()
        return resource

    async def soft_delete(self, resource: CmdbResource) -> None:
        resource.deleted_at = datetime.now(UTC)
        await self._session.flush()

    async def count_by_model(self) -> dict[int, int]:
        """按模型统计实例数量。"""
        result = await self._session.execute(
            select(CmdbResource.model_id, func.count())
            .where(CmdbResource.deleted_at.is_(None))
            .group_by(CmdbResource.model_id)
        )
        return {row[0]: row[1] for row in result.all()}

    async def count_by_status(self) -> dict[str, int]:
        """按状态统计（NULL = 无状态概念的资源类型，不入分布）。"""
        result = await self._session.execute(
            select(CmdbResource.status, func.count())
            .where(
                CmdbResource.deleted_at.is_(None),
                CmdbResource.status.is_not(None),
            )
            .group_by(CmdbResource.status)
        )
        return {row[0]: row[1] for row in result.all()}

    async def count_by_provider(self) -> dict[str, int]:
        """按云厂商统计。"""
        result = await self._session.execute(
            select(CmdbResource.provider, func.count())
            .where(CmdbResource.deleted_at.is_(None), CmdbResource.provider.isnot(None))
            .group_by(CmdbResource.provider)
        )
        return {row[0]: row[1] for row in result.all()}

    async def total_count(self) -> int:
        """总实例数。"""
        result = await self._session.execute(
            select(func.count()).select_from(
                select(CmdbResource.id).where(CmdbResource.deleted_at.is_(None)).subquery()
            )
        )
        return result.scalar() or 0

    async def search_options(
        self,
        *,
        keyword: str | None = None,
        model_id: int | None = None,
        status: str | None = None,
        limit: int = 20,
    ) -> list[tuple[CmdbResource, str]]:
        """选择器轻量搜索：返回 (resource, model_code)，仅带渲染所需字段。"""
        query = (
            select(CmdbResource, CmdbModel.code)
            .join(CmdbModel, CmdbResource.model_id == CmdbModel.id)
            .where(CmdbResource.deleted_at.is_(None))
        )
        if model_id is not None:
            query = query.where(CmdbResource.model_id == model_id)
        if status is not None:
            query = query.where(CmdbResource.status == status)
        if keyword:
            like_pattern = f"%{keyword}%"
            # 全局搜索语义：资源标签（cmdb_resource_tags）与 fields（IP/主机名等扩展属性）一并匹配
            tag_match = exists().where(
                CmdbResourceTag.resource_id == CmdbResource.id,
                or_(
                    CmdbResourceTag.tag_key.ilike(like_pattern),
                    CmdbResourceTag.tag_value.ilike(like_pattern),
                ),
            )
            query = query.where(
                or_(
                    CmdbResource.name.ilike(like_pattern),
                    CmdbResource.provider_id.ilike(like_pattern),
                    tag_match,
                    cast(CmdbResource.fields, String).ilike(like_pattern),
                )
            )
        query = query.order_by(CmdbResource.id.desc()).limit(limit)
        result = await self._session.execute(query)
        return list(result.all())
