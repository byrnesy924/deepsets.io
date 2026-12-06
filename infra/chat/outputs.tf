output "table_name" { # the Lambda's CHAT_TABLE (step 4.6)
  value = aws_dynamodb_table.chat.name
}

output "function_url" { # the Worker's CHAT_ORIGIN (step 4.8); not secret, but not advertised
  value = aws_lambda_function_url.chat.function_url
}

output "table_arn" { # scopes the Lambda role's DynamoDB permissions (step 4.6)
  value = aws_dynamodb_table.chat.arn
}
