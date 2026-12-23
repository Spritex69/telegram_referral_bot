# Статусы заявок на вывод
# Используем только эти константы — никаких строк 'pending' по всему коду

ORDER_PENDING  = "pending"   # новая, ждёт решения
ORDER_APPROVED = "approved"  # одобрена, подарок не отправлен
ORDER_PAID     = "paid"      # оплачена, уходит в архив
ORDER_REJECTED = "rejected"  # отклонена, звёзды возвращены

# Статусы для отображения в архиве
ORDER_ACTIVE_STATUSES   = (ORDER_PENDING, ORDER_APPROVED)
ORDER_ARCHIVED_STATUSES = (ORDER_PAID, ORDER_REJECTED)

ORDER_EMOJI = {
    ORDER_PENDING:  "⏳",
    ORDER_APPROVED: "✅",
    ORDER_PAID:     "💸",
    ORDER_REJECTED: "❌",
}

ORDER_LABEL = {
    ORDER_PENDING:  "Ожидает",
    ORDER_APPROVED: "Одобрена, не оплачена",
    ORDER_PAID:     "Оплачена",
    ORDER_REJECTED: "Отклонена",
}
