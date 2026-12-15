# Firehose template releases

The Direct Firehose CloudFormation template is maintained and published from `pydantic/platform`, not from this repository:

- Source template and release manifest: `src/services/logfire-frontend/src/app/cloud/firehose-template.v2.json` and `firehose-template-release.json`.
- S3 publication: managed via Pulumi in `infra/projects/public/src/templates.ts` (`public/prod` stack), which publishes the immutable content-addressed object to `https://s3.us-east-1.amazonaws.com/pydantic-logfire-templates/firehose/<version>/<sha256>.json`.

CloudFormation quick-create links fetch the template over HTTPS from Amazon S3 and do not accept a generic HTTPS server or Google Cloud Storage URL.
See the [supported quick-create URL formats](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/cfn-console-create-stacks-quick-create-links.html).

## Release workflow

1. Update the template and `sha256` (and bump the version for incompatible changes) in `pydantic/platform`. Keep deployment endpoints and project credentials out of the template.
2. Deploy `public/prod` so the new content-addressed S3 object is live, and verify the public HTTPS URL returns `200` with bytes matching `sha256` in `firehose-template-release.json`. Previously published objects are retained (`retainOnDelete: true`) so existing links keep working.
3. Roll out the compatible Direct Firehose receiver and verify live AWS delivery before directing users to a new version.
4. Update `templateUrl` in `pydantic/platform`'s `firehose-template-release.json` and update the download link in `docs/how-to-guides/aws-firehose.md` in this repository.

## Bucket rules

The publication bucket must serve only public templates (`s3:GetObject` over HTTPS under `firehose/*`, with bucket listing and public ACLs blocked).
Keep public access blocked on the customer backup bucket that the template creates.
Do not put credentials or customer telemetry in the template publication bucket.
