# Firehose template releases

`logfire-firehose-v2.json` is the source template for CloudWatch logs and metrics.
Keep deployment endpoints and project credentials out of this file.
The console launch fetches the template over HTTPS from Amazon S3.
CloudFormation does not accept a generic HTTPS server or Google Cloud Storage URL.
See the [supported quick-create URL formats](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/cfn-console-create-stacks-quick-create-links.html).
Downloadable copies can use another host.

Roll out the compatible Direct Firehose receiver before directing users to version 2. Verify delivery from an AWS metric stream through to stored statistics on that deployment.

Publish to an existing public template bucket with the AWS CLI:

```bash
make publish-firehose-template FIREHOSE_PUBLISH_ARGS='--profile PROFILE --expected-account ACCOUNT_ID --region REGION --bucket BUCKET --output-manifest /path/to/release.json --output-template /path/to/bundled-template.json'
```

The script validates the account and template before upload.
It writes an object under `firehose/v2/<sha256>.json` without replacing existing objects.
It verifies the public object bytes before it writes the manifest and optional bundle.
The consumer must check the bundled bytes against the manifest fingerprint.
Before publication, the guide serves the bundled template as a download and the manifest has a null `templateUrl`. Copy the verified publisher manifest into Platform to enable one-click launch. The published bytes must match the bundle.
This publisher releases version 2 in AWS commercial regions.
For an incompatible release, add a new versioned template file.
Update `TEMPLATE`, the `firehose/v2/` key prefix, and the manifest version in the publisher together.
Keep the old versioned source and published objects available.

The bucket must serve only public templates.
Keep public access blocked on the customer backup bucket that the template creates.
Do not put credentials or customer telemetry in the template publication bucket.
