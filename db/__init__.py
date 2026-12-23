from db.connection import init_db, close_db

from db.users import (
    add_user,
    activate_user,
    get_user_balance,
    save_trust_score,
    get_user_trust_score,
    find_user_by_username,
    find_user_by_id,
    add_stars,
    get_referrals_count,
    get_active_referrals,
    MERCY_LIMIT,
)

from db.staking import (
    grant_initial_reward,
    mark_unsubscribed,
    apply_staking_upgrades,
    get_staking_snapshot,
    get_balance_with_potential,
    get_frozen_details,
    check_frozen_consistency,
)

from db.orders import (
    create_order_safe,
    approve_order,
    mark_order_paid,
    reject_order,
    get_pending_orders,
    get_approved_orders,
    get_orders_archive,
    get_archive_total,
)

from db.referrals import (
    add_pending_referral,
    approve_pending_referral,
    reject_pending_referral,
    get_pending_referrals_for_admin,
    get_pending_referrals_count,
)

from db.invite import (
    get_invite_link,
    get_all_invite_links,
    set_invite_link,
    create_invite_link,
    get_invite_history,
    get_invite_links_for_channels,
)

from db.channels import (
    get_active_channels,
    get_active_channel_ids,
    add_channel,
    remove_channel,
    set_rotate_period,
    get_channel,
    get_channels_with_stats,
)

from db.admin import (
    get_admin_stats,
    get_users_paginated,
    get_top_by_balance,
    get_top_by_refs,
    get_referrals_detailed,
    get_referral_summary,
    admin_set_balance,
    admin_add_balance,
    admin_set_referrer,
    admin_set_trust,
    admin_set_active,
    admin_delete_order,
)

from db.utils import (
    format_user,
    format_referral_summary,
    referral_status,
)
