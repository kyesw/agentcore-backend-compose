# Backend Integration Tests with docker compose and AWS Emulator on AgentCore Runtime Instances

Amazon Bedrock AgentCore Runtime Instances의 `PRIVILEGED` 권한 모드로 에이전트 세션 안에서 Docker 엔진을 실행하고, 백엔드 서비스가 의존하는 오픈 소스 프로젝트와 AWS 관리형 서비스를 `docker compose`로 함께 띄워 엔드 투 엔드 통합 테스트를 돌리는 예제입니다. 컨테이너 이미지가 있는 오픈 소스 프로젝트(메시지 브로커, 캐시, 데이터베이스, 검색 엔진 등)은 compose 서비스로 그대로 띄우고, 컨테이너로 띄울 수 없는 AWS 관리형 서비스는 [AWS Emulator](https://docs.aws.amazon.com/emulator/latest/userguide/what-is-service.html)가 대신합니다.

예제로는 Kafka와 Redis를 쓰는 Java 주문 서비스를 골랐습니다. Kafka와 Redis 자체가 목적은 아니며, compose 파일의 서비스만 바꾸면 PostgreSQL, MySQL, RabbitMQ, OpenSearch 같은 다른 오픈 소스 프로젝트에도 같은 구성을 쓸 수 있습니다.

에이전트 런타임의 `capacityProviderConfiguration.operatingSystemConfiguration.linux.privilegeMode`를 `PRIVILEGED`로 지정하면 에이전트 컨테이너가 `docker run --privileged`와 같은 권한으로 실행되어, 에이전트가 자기 세션 안에서 컨테이너 엔진을 운영할 수 있습니다([개발자 안내서](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-instances-privilege-mode.html)). AWS 관리형 서비스는 AWS Emulator가 대신하므로 테스트에 AWS 계정의 실제 리소스가 필요 없습니다. 이 예제는 그 위에서 다음을 확인합니다.

- `PRIVILEGED` 컨테이너 에이전트 안에서 dockerd 실행 (데이터는 capacity provider 볼륨, 유닉스 소켓만 사용)
- 노트북에서 쓰는 compose 파일 그대로 오픈 소스 프로젝트(예제에서는 Kafka, Redis)와 AWS Emulator를 띄우고 Gradle로 JUnit 통합 테스트 실행
- 애플리케이션 코드 변경 없이(엔드포인트 설정만으로) DynamoDB, S3, SQS, STS 호출을 AWS Emulator로 보내기
- `STANDARD` 모드에서는 dockerd가 시작되지 않는 것, `PRIVILEGED` 세션에 `STANDARD` 에이전트가 붙지 못하는 것
- 미리 빌드한 이미지, Gradle 캐시, 볼륨 처리량, 인스턴스 유형(Graviton 포함)에 따른 콜드 스타트 차이와 여러 세션 동시 실행

## 왜 AWS Emulator가 필요한가

오픈 소스 프로젝트는 컨테이너 이미지가 있어 compose로 띄우면 되지만, 애플리케이션이 호출하는 AWS 관리형 서비스(이 예제에서는 DynamoDB, S3, SQS)는 컨테이너로 띄울 수 없습니다. 통합 테스트에서 이 부분을 처리하는 방법은 보통 세 가지입니다.

- **실제 AWS 계정의 리소스를 쓰기**: 가장 정확하지만, 테스트 환경에 AWS 자격 증명이 들어가야 하고, 테스트마다 테이블·버킷·큐를 만들고 지워야 하며, 동시에 도는 테스트끼리 리소스 이름이 겹치지 않게 관리해야 합니다. 정리에 실패하면 비용과 잔여 리소스가 남습니다.
- **목(mock)이나 서드파티 에뮬레이터 쓰기**: 빠르지만, 서비스가 실제로 돌려주는 오류와 동작을 직접 흉내 내야 하므로 실제 AWS와 어긋나기 쉽습니다.
- **AWS Emulator 쓰기**: AWS API를 로컬에서 제공하는 AWS의 에뮬레이터입니다. AWS SDK와 CLI는 엔드포인트만 바꾸면 코드 변경 없이 에뮬레이터를 호출하고, 에뮬레이터는 구현한 API에 대해 AWS와 같은 결과와 같은 오류를 돌려주는 것을 목표로 합니다.

이 예제가 AWS Emulator를 compose 서비스로 쓰는 이유는 다음과 같습니다.

- **자격 증명이 필요 없습니다.** 에뮬레이터는 시작할 때마다 그 실행에서만 유효한 키를 만듭니다. 테스트 컨테이너에는 이 키만 들어가고, 실제 AWS 자격 증명은 들어가지 않습니다.
- **세션마다 깨끗한 상태로 시작합니다.** 에뮬레이터는 상태를 메모리에만 두므로, 세션을 새로 시작하면 빈 계정(`000000000000`)에서 시작합니다. 테스트가 리소스를 정리하지 않아도 되고, 동시에 실행한 세션끼리 서로 영향을 주지 않습니다.
- **AWS와 같은 오류를 확인할 수 있습니다.** 이 예제의 테스트는 코드가 의존하는 `ConditionalCheckFailedException`, `ValidationException`, `NoSuchKey`, `QueueDoesNotExist`가 실제와 같은 형태로 오는지 확인합니다.
- **compose 파일 하나로 어디서나 같습니다.** 노트북, CI, AgentCore 세션이 같은 compose 파일로 같은 스택을 띄웁니다. 에뮬레이터를 에이전트 이미지에 넣는 대신 compose 서비스로 두면, 에이전트 이미지는 Docker와 작은 드라이버로 남아 다른 프로젝트의 compose 파일도 실행할 수 있고, 에뮬레이터도 다른 오픈 소스 프로젝트처럼 자기 네트워크 네임스페이스에서 실행됩니다.

한계도 있습니다. AWS Emulator는 IAM 정책을 AWS와 같은 방식으로 평가하지 않으므로 권한 테스트에는 쓸 수 없고, 서비스와 기능에 따라 충실도가 다릅니다([Fidelity](https://docs.aws.amazon.com/emulator/latest/userguide/fidelity.html)). 에뮬레이터로 대부분의 통합 테스트를 돌리고, 권한과 에뮬레이터가 다루지 않는 동작은 실제 AWS 계정에서 작은 테스트 묶음으로 확인하는 구성을 권장합니다.

## 구성

```
.
├── lab.py                        # setup / images / runtimes / capacity / scenario / invoke / cleanup
├── agent/
│   ├── agent.py                  # 프로브 에이전트 (GET /ping, POST /invocations): dockerd와 compose 스택을 다룸
│   └── Dockerfile                # docker:dind + python3 + tini + app/ + compose/
├── app/                          # 테스트 대상 Java 17 서비스 (order-pipeline)와 JUnit 통합 테스트
├── compose/
│   ├── docker-compose.yml        # 예제 오픈 소스 프로젝트(Kafka, Redis), AWS Emulator, Gradle 테스트 러너
│   ├── aws-emulator/Dockerfile   # AWS Emulator 이미지 (RPM, 멀티 스테이지)
│   └── test-runner/Dockerfile    # Gradle 의존성 캐시를 넣은 테스트 러너 이미지
├── tests/                        # AWS 없이 실행하는 에이전트와 lab.py 테스트
└── requirements.txt
```

```
InvokeAgentRuntime / InvokeAgentRuntimeCommand (runtimeSessionId = S)
        │
        ▼
┌──────────── capacity provider (LINUX_X86_64 또는 LINUX_ARM64) ─────────────────────────────┐
│  세션 S = EC2 인스턴스 1대, 보안 그룹 인바운드 없음, NAT 게이트웨이로 이미지 받기              │
│  ┌──────────── compose 런타임 (PRIVILEGED) ─────────────────────────────────────────────┐ │
│  │ agent.py ── dockerd (unix 소켓, --data-root=/mnt/work/docker, 메타데이터 차단 규칙)          │ │
│  │                └─ compose 프로젝트 orders-it                                           │ │
│  │                     kafka   redis   aws-emulator ◄── tests (Gradle, 에뮬레이터 네임스페이스 공유) │ │
│  └───────────────────────────────────────────────────────────────────────────────────────┘ │
│  세션 볼륨 /mnt/work: dockerd 데이터, 테스트 프로젝트 사본                                     │
└────────────────────────────────────────────────────────────────────────────────────────────┘
```

예제 서비스 `order-pipeline`은 `POST /orders` 요청을 받아 Redis로 멱등성 키를 확인하고, DynamoDB에 주문을, S3에 영수증을 쓰고, Kafka에 `OrderPlaced` 이벤트를 발행합니다. 같은 프로세스의 워커가 이벤트를 소비해 DynamoDB 상태를 조건부 업데이트로 `FULFILLED`로 바꾸고, SQS로 알림을 보내고, Redis 캐시를 갱신합니다. 통합 테스트(`app/src/test`)는 전체 흐름, 멱등성, Kafka 재전송 시 중복 알림 방지, 동시 주문 25건, 입력 검증, AWS 오류 형태(`ConditionalCheckFailedException`, `ValidationException`, `NoSuchKey`, `QueueDoesNotExist`)를 확인합니다. 테스트는 `AWS_ENDPOINT_URL`이 설정되어 있고 STS가 에뮬레이터 계정 `000000000000`을 돌려줄 때만 실행되므로, 설정이 잘못되어도 실제 AWS 계정에 리소스를 만들지 않습니다.

`agent.py`는 정해진 동작(`diag`, `engine`, `registry_login`, `up`, `test`, `job`, `report`, `ps`, `logs`, `engine_log`, `down`)만 받고, 페이로드의 명령 문자열을 실행하지 않습니다. 서비스 이름과 작업 이름은 정해진 목록에서만 받습니다. 레지스트리와 이미지는 `lab.py`가 런타임 환경 변수 `LAB_IMAGE_REPO`로 지정한 ECR 리포지토리 하나만 받으므로, 호출하는 쪽이 다른 계정의 이미지를 실행하게 할 수 없습니다.

`agent.py`는 AI 에이전트가 아니라 테스트 하네스입니다. AgentCore Runtime이 실행하는 컨테이너를 "에이전트"라고 부르기 때문에 이름이 이렇게 붙었을 뿐, 모델을 호출하지 않고 정해진 동작을 정해진 순서로 실행합니다. AI 코딩 에이전트는 이 환경을 그대로 자기 QA에 쓸 수 있습니다. 예를 들어 코드를 고친 뒤 `up`, `test`, `report` 동작을 도구로 호출해 통합 테스트를 돌리고, 결과를 읽어 다시 고치는 흐름입니다. 정해진 동작만 열어 두면 `PRIVILEGED` 세션에서도 에이전트가 할 수 있는 일이 제한되고, 더 자유로운 탐색이 필요하면 `InvokeAgentRuntimeCommand`로 세션 안에서 셸 명령을 실행할 수도 있습니다. 이 경우 에이전트가 인스턴스의 root 권한을 가지므로 아래 보안 참고를 함께 검토하세요.

## 사전 준비

- AWS 계정과 자격 증명, Runtime Instances를 쓸 수 있는 리전 (측정: `ap-northeast-2`)
- Python 3.10 이상, `pip install -r requirements.txt` (boto3 1.44 이상)
- buildx가 있는 Docker. `images`는 기본으로 `linux/amd64`와 `linux/arm64` 이미지를 함께 빌드합니다 (다른 아키텍처는 QEMU 에뮬레이션으로 빌드)
- 로컬에서 먼저 확인할 때는 Docker만 있으면 됩니다

## 로컬에서 먼저 실행하기

compose 스택은 AgentCore와 상관없이 그대로 동작합니다. Apple silicon에서는 `EMU_RPM_ARCH=aarch64`를 지정하세요.

```bash
cd compose
docker compose up -d --wait kafka redis aws-emulator
docker compose --profile test run --rm tests
docker compose --profile test down -v
```

## AgentCore Runtime Instances에서 실행

```bash
pip install -r requirements.txt

# VPC(NAT 포함), IAM 역할, ECR 리포지토리, capacity provider (m8i.xlarge)
python lab.py --region ap-northeast-2 setup
#   기존 네트워크를 쓰려면: setup --subnets subnet-aaa,subnet-bbb --security-group sg-ccc (인바운드 규칙 없는 보안 그룹)

python lab.py images      # agent, aws_emulator, test_runner 이미지를 빌드해 ECR에 올림
python lab.py runtimes    # compose (PRIVILEGED), standard (STANDARD)

python lab.py scenario standard                  # STANDARD에서는 dockerd가 시작되지 않음
python lab.py scenario compose                   # 세션 안에서 에뮬레이터 이미지를 빌드해 compose up, 테스트 2회
python lab.py scenario compose --prebuilt        # 미리 빌드한 에뮬레이터·테스트 러너 이미지를 받아서 사용
python lab.py scenario scale --sessions 5 --prebuilt   # 새 세션 5개를 동시에

# 다른 인스턴스 유형이나 볼륨 처리량: capacity provider는 만든 뒤 바꿀 수 없으므로 새로 만들어 런타임을 붙입니다
python lab.py capacity --instance-type m8g.xlarge                          # Graviton (LINUX_ARM64)
python lab.py capacity --instance-type m8i.xlarge --throughput 1000        # gp3 1000 MiB/s, 6000 IOPS
python lab.py scenario scale --sessions 3 --prebuilt --runtime compose_m8g_xlarge

python lab.py invoke compose diag --session <id>   # 동작 하나 호출
python lab.py cleanup
```

결과는 `.lab_data/<region>/results/*.json`에 남습니다. `.lab_data/`는 Git에 올라가지 않습니다.

## 동작 방식

- **dockerd**: `docker:dind` 이미지의 `dockerd-entrypoint.sh`가 cgroup v2 중첩을 준비합니다. 인자 없이 실행하면 인증 없는 `tcp://0.0.0.0:2375`를 추가하므로, `--host=unix:///var/run/docker.sock`과 `--data-root=/mnt/work/docker`를 명시합니다. 컨테이너 엔진의 데이터는 개발자 안내서대로 capacity provider 볼륨에 둡니다.
- **AWS Emulator 연결**: 에뮬레이터는 기본값인 `127.0.0.1:9297`에서 듣고, 인증서도 루프백 주소용입니다. 테스트 러너를 `network_mode: service:aws-emulator`로 에뮬레이터와 같은 네트워크 네임스페이스에 두어 `https://127.0.0.1:9297`로 접근하게 했습니다. 에뮬레이터가 모드 0600으로 쓰는 키와 `truststore.p12`를 읽도록 같은 uid(1000)로 실행하고, 신뢰 저장소는 Gradle이 아닌 테스트 JVM에만 지정합니다(`app/build.gradle.kts`).
- **AWS SDK 설정**: `Aws.java`는 `AWS_ENDPOINT_URL`이 있을 때만 엔드포인트, S3 경로 방식 주소, 호스트 접두사 주입 끄기를 적용합니다. 실제 AWS에서의 동작은 바뀌지 않습니다.
- **미리 빌드한 이미지**: `--prebuilt`는 호출하는 쪽이 이 리포지토리의 이미지 받기만 허용한 IAM 역할(`<name>-pull-*`)로 ECR 토큰을 발급해 `registry_login` 동작으로 넘깁니다. 에이전트는 호출자의 자격 증명을 보지 않고, 토큰은 그 `up`이 끝나면 `docker logout`으로 지웁니다.
- **세션 ID**: 끝난 세션의 `runtimeSessionId`로 다시 호출하면 새 인스턴스에 이전 세션의 `/mnt/work` 내용이 다시 마운트되었습니다(이미지 캐시가 남음). 새 세션 ID는 빈 볼륨으로 시작합니다. 이 동작에 의존하기 전에 개발자 안내서의 볼륨 수명 설명을 확인하세요.

## 보안 참고

### 격리 단위와 `PRIVILEGED`

[보안 모델 문서](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-instances-security.html)에 따르면 Runtime Instances의 격리 단위는 세션이고, 세션 하나가 EC2 인스턴스 하나에 대응합니다. `PRIVILEGED` 세션에는 그 에이전트 하나만 실행되고, root 권한은 자기 인스턴스 안에서만 유효합니다. 다른 세션이나 AgentCore, 다른 계정에는 추가 권한이 생기지 않습니다.

다만 그 인스턴스는 고객 계정과 VPC 안에 있습니다. 세션 안에서 도는 코드는 인스턴스에 있는 자격 증명을 읽고, VPC 안의 다른 리소스에 연결하고, NAT로 인터넷에 데이터를 보낼 수 있습니다. 위험은 다른 세션이 아니라 이 세 경로에서 생깁니다. 우리 팀이 작성한 코드만 실행한다면 위험이 작지만, 오염된 오픈 소스 라이브러리(Gradle 의존성), AI 에이전트가 만든 코드, 외부 기여자의 PR처럼 모두 믿을 수 없는 코드가 섞이면 세 경로를 모두 막아야 합니다. 이 예제에서 root인 것은 `agent.py`와 dockerd뿐이고, 테스트 대상 코드(Gradle, JUnit)는 compose가 띄운 일반 컨테이너에서 uid 1000으로 실행됩니다.

### 1. 자격 증명: 에이전트가 막습니다 (측정함)

세션 안에서 닿을 수 있는 자격 증명은 두 가지였습니다.

| 출처 | 내용 | 막기 전 | `engine` 이후 |
|---|---|---|---|
| 인스턴스 메타데이터 서비스(169.254.169.254) | capacity provider 인스턴스 역할 | 에이전트와 호스트 네트워크 컨테이너에서 받을 수 있음. bridge 컨테이너는 IMDSv2 홉 제한으로 닿지 않음 | 모두 차단 |
| 런타임 메타데이터 엔드포인트(`AWS_EC2_METADATA_SERVICE_ENDPOINT`, 기본 게이트웨이의 세션별 포트) | 에이전트 런타임 **실행 역할** | 에이전트, bridge 컨테이너, 호스트 네트워크 컨테이너 모두 받을 수 있음(홉 제한이 적용되지 않음) | 모두 차단 |

`engine` 동작은 dockerd가 준비된 직후 두 대상을 `OUTPUT`(에이전트와 호스트 네트워크 컨테이너)과 `DOCKER-USER`(dockerd가 전달하는 컨테이너) 체인에서 거부하고, 컨테이너 네트워크에서 에이전트의 8080 포트로 오는 연결도 거부합니다. 테스트 대상 코드가 에이전트에 직접 `down`이나 `registry_login`을 보내지 못하게 하기 위해서입니다. 규칙은 넣은 뒤 다시 확인하며, 하나라도 빠지거나 AgentCore가 준 실행 역할 엔드포인트를 해석하지 못하면 `up`과 `test`가 실행을 거부합니다(fail closed). IPv6 메타데이터 주소(`fd00:ec2::254`)도 가능하면 함께 막습니다. 기본 게이트웨이는 기본 경로이자 AgentCore가 에이전트에 보내는 요청의 출발지이므로, 게이트웨이 전체가 아니라 실행 역할 엔드포인트 포트로 가는 **새 연결만** 막습니다. 규칙을 넣은 뒤에도 DNS, HTTPS 아웃바운드, 에이전트 호출, 프라이빗 ECR 로그인, compose 스택과 테스트가 정상 동작했습니다. 이 에이전트는 자기 AWS 자격 증명이 필요 없으므로(ECR은 `registry_login`으로 받은 토큰을 씀) 둘 다 막을 수 있습니다. 에이전트 코드가 실행 역할로 AWS를 호출해야 하는 이미지라면 `LAB_BLOCK_METADATA=0`으로 끄고, 테스트 컨테이너 쪽(`DOCKER-USER`)만 막도록 바꾸세요.

컨테이너를 탈출해 인스턴스 root를 얻은 코드는 이 규칙을 지울 수 있습니다. 그래서 마지막 방어선은 역할의 권한입니다. 실행 역할은 이 리포지토리의 이미지 받기와 로그 쓰기만 허용하고, 인스턴스 역할은 관리형 정책(`PutSystemLogEvents`)만 씁니다. 실행 역할에 테스트와 관계없는 권한을 주지 마세요.

### 2. 데이터 유출: 필요한 곳으로만 아웃바운드를 허용하세요

세션의 컨테이너는 NAT 게이트웨이로 인터넷 어디로든 연결할 수 있으므로, 테스트 중에 실행된 코드가 소스 코드나 테스트 데이터를 밖으로 보낼 수 있습니다. 이 예제는 아웃바운드를 제한하지 않습니다. 운영 환경에서는 아웃바운드를 모두 막는 대신 **필요한 곳만 허용하는 목록**을 두세요. 보통 허용할 곳은 이미지를 받는 레지스트리(ECR, VPC 엔드포인트), 테스트가 연동하는 내부 테스트 서버, 그 밖에 테스트에 꼭 필요한 외부 서비스 정도입니다.

- capacity provider 보안 그룹의 아웃바운드를 VPC 엔드포인트(ECR, S3), 필요한 레지스트리, 연동할 테스트 서버의 주소·포트(또는 보안 그룹)로 좁히기
- NAT 앞에 AWS Network Firewall을 두고 도메인 허용 목록 적용
- 이미지는 ECR pull-through cache로 미러링해 외부 레지스트리로 나가는 연결을 없애기

테스트 러너 이미지에 Gradle 의존성을 미리 넣어 두면(`compose/test-runner`), 테스트 컨테이너 자체는 인터넷이 없는 compose 네트워크(`internal: true`)에서도 실행할 수 있습니다.

### 3. 내부 네트워크: 운영 리소스와 분리하고 테스트 서버만 연결하세요

세션은 지정한 VPC와 서브넷 안에서 실행되므로, 같은 VPC의 데이터베이스나 내부 API에 연결할 수 있습니다. 막아야 할 것은 내부망 전체가 아니라 **운영 리소스**입니다. 운영 리소스로 가는 경로가 없는 테스트 전용 VPC나 서브넷에서 실행하고, 테스트가 연동해야 하는 내부 테스트 서버는 같은 테스트 VPC에 두거나, 그 서버가 있는 곳으로만 경로(VPC 피어링, Transit Gateway 라우트)와 보안 그룹 규칙을 열어 주세요. 가장 확실하게는 테스트 전용 AWS 계정에서 SCP로 할 수 있는 일을 제한하세요. 그러면 최악의 경우에도 영향이 그 계정 안에 머뭅니다.

정리하면 테스트 세션이 갈 수 있는 곳은 레지스트리, 연동할 테스트 서버, 꼭 필요한 외부 서비스뿐이고, 그 밖은 모두 막습니다.

### 그 밖의 참고

- **인바운드 경로가 없습니다.** 보안 그룹에 인바운드 규칙이 없고, Instances 에이전트에는 `InvokeAgentRuntime`으로만 닿습니다. dockerd는 TCP 리스너가 없고, compose 서비스는 포트를 게시하지 않습니다.
- **제어 평면 권한**: `PRIVILEGED`를 설정할 수 있는 `CreateAgentRuntime`·`UpdateAgentRuntime`과, 에이전트와 같은 root 권한으로 셸 명령을 실행하는 `InvokeAgentRuntimeCommand`는 파이프라인 역할에만 허용하고, CloudTrail로 `privilegeMode` 변경을 감시하세요.
- **세션 ID**: 끝난 세션 ID로 다시 호출하면 이전 세션의 볼륨이 돌아오므로, 신뢰할 수 없는 코드를 실행할 때는 실행마다 새 세션 ID를 쓰세요.
- **오픈 소스 프로젝트 이미지의 기본 설정**: 공개 이미지는 개발 편의를 위해 관리 포트를 열어 두는 경우가 있습니다. 예를 들어 `apache/kafka` 이미지는 기본으로 인증 없는 JMX를 모든 주소에 엽니다. 이 예제는 `KAFKA_JMX_OPTS=-Dcom.sun.management.jmxremote=false`로 끄고, 모든 오픈 소스 프로젝트를 자기 네트워크 네임스페이스에서 실행합니다. 다른 오픈 소스 프로젝트로 바꿀 때도 같은 점을 확인하세요.
- 테스트 컨테이너에는 에뮬레이터가 실행마다 만드는 키만 들어가고, `AWS_EC2_METADATA_DISABLED=true`로 SDK가 메타데이터 서비스에서 자격 증명을 찾지 않습니다. AWS Emulator는 IAM 정책을 AWS와 같은 방식으로 평가하지 않으므로 권한 테스트에는 쓰지 마세요.
- **테스트 대상 코드가 쓰는 디렉터리**: 테스트 컨테이너는 볼륨의 프로젝트 사본(`/mnt/work/orders-it/app`)에 쓸 수 있습니다. 에이전트는 root로 그 사본을 다시 만들 때 이전 사본을 지운 뒤 복사하고, JUnit 결과는 심볼릭 링크나 FIFO가 아닌 일반 파일만 읽습니다.
- **STS 계정 확인은 테스트 안에만 있습니다.** `EndToEndTest`는 에뮬레이터 계정이 아니면 실행을 거부하지만, 이 확인은 애플리케이션 코드(`Main`, `Aws`)에는 없습니다. 테스트 클래스를 추가할 때도 같은 확인을 거치게 하세요.
- **공급망**: 이 예제는 이미지를 다이제스트가 아닌 태그로 지정하고, AWS Emulator RPM은 `LTS/latest` 채널에서 받으며 GPG 서명을 확인하지 않습니다([확인 절차](https://docs.aws.amazon.com/emulator/latest/userguide/getting-started-linux.html)). Kafka 이미지는 Docker Hub에서 받고, Gradle 의존성 검증 파일도 없습니다. 운영 환경에서는 이미지 다이제스트와 에뮬레이터 버전을 고정하고, RPM 서명과 Gradle 의존성(`verification-metadata.xml`)을 검증하고, 이미지는 ECR로 미러링하세요.
- **받기 전용 역할의 신뢰 범위**: `lab.py`는 받기 전용 역할을 자신을 실행한 역할 전체가 맡을 수 있게 만듭니다. 이 역할은 한 리포지토리의 이미지 받기만 허용하지만, 팀에서 쓸 때는 파이프라인 역할로 좁히세요.

## 비용과 정리

존재하는 동안 NAT 게이트웨이(`--subnets`를 쓰지 않은 경우), ECR 저장 비용, 살아 있는 세션마다 EC2 인스턴스 한 대와 EBS 볼륨이 청구됩니다. Runtime Instances는 EC2 비용에 AgentCore 관리 수수료를 더해 청구합니다. 시나리오는 끝나면 세션을 종료하고(`--keep` 제외), `cleanup`은 세션, 런타임, capacity provider, ECR 리포지토리, 로그 그룹, 이 스크립트가 만든 네트워크, IAM 역할을 삭제합니다. `--subnets`로 지정한 기존 네트워크는 삭제하지 않습니다.

## 라이선스

MIT-0. [LICENSE](LICENSE)를 참고하세요.
