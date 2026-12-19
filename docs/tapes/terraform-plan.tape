Output docs/assets/terraform-plan.gif
Set Height 540
Set WaitPattern /docchat \$\s*$/
Source docs/tapes/common.tape

Hide
Type "export TF_CLI_ARGS_plan=-no-color && clear"
Enter
Show

Type "# Plan the OCI Always Free stack with dummy credentials (nothing is created)"
Enter
Type "scripts/tf-plan-offline.sh oci | grep -E 'will be created|^Plan:'"
Enter
Wait@180s
Sleep 3s

Type "# Same app on AWS: ECS Fargate + ALB + RDS (plan-only, mock credentials)"
Enter
Type "scripts/tf-plan-offline.sh aws | grep -E 'aws_(ecs|lb|db)_.* will be created|^Plan:'"
Enter
Wait@180s
Sleep 4s
